"""4-layer honest post-deploy verifier ($0 LLM cost unless something fails).

Stamps `<!-- agentic-sre-verified sha=... at=... -->` when closing an issue so
`poll_incidents.py` never reopens it until genuinely NEW post-deploy events occur.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any

from agentic_sre.config import get_owner, load_config
from agentic_sre.fetch_logs import extract_error_signature, fetch_runtime_logs, sweep_logs_for_regression
from agentic_sre.notify import notify_all
from agentic_sre.sources import (
    check_datadog_recurrence,
    check_sentry_rate_per_hour,
    check_sentry_recurrence,
    make_verified_marker,
    parse_issue_marker,
)


def check_healthcheck(url: str, expected_status: int = 200) -> tuple[bool, str]:
    if not url:
        return True, "no boot healthcheck configured"
    req = urllib.request.Request(url, headers={"User-Agent": "agentic-sre-verify"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            ok = resp.status == expected_status
            return ok, f"HTTP {resp.status} (expected {expected_status})"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code} (expected {expected_status})"
    except Exception as exc:  # noqa: BLE001
        return False, f"request error: {exc}"


def check_smoke_cmd(cmd: str) -> tuple[bool, str]:
    if not cmd:
        return True, "no smoke_cmd configured"
    res = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=180)
    if res.returncode == 0:
        return True, "smoke_cmd passed"
    detail = (res.stderr or res.stdout or "").strip()[:300]
    return False, f"smoke_cmd exit {res.returncode}: {detail}"


def classify_verifiability(
    *,
    source: str,
    prior_rate_per_hour: float | None,
    window_minutes: int,
    has_smoke_cmd: bool,
    has_log_cmd: bool,
) -> tuple[str, str]:
    if has_smoke_cmd:
        return "active", "targeted smoke_cmd configured"
    if source == "sentry" and prior_rate_per_hour is not None:
        expected = prior_rate_per_hour * (window_minutes / 60.0)
        if expected >= 3.0:
            return "active", f"frequent bug (~{expected:.1f} events expected in {window_minutes}m)"
        return "watching", f"low-frequency/scheduled bug (~{prior_rate_per_hour:.2f} events/hr)"
    if source == "datadog":
        return "active", "Datadog monitor state check"
    if has_log_cmd:
        return "watching", "runtime log sweep checked deploy health; rare bugs stay armed"
    return "watching", "no active error feed or smoke_cmd; deploy checked and armed for recurrence"


def run_single_pass(
    cfg: dict[str, Any],
    *,
    source: str,
    external_id: str,
    issue_title: str,
    deployed_sha: str,
    since_iso: str,
) -> tuple[bool, str]:
    deploy_cfg = cfg.get("deploy", {})

    ok, msg = check_healthcheck(
        str(deploy_cfg.get("healthcheck_url") or ""),
        int(deploy_cfg.get("healthcheck_expected_status") or 200),
    )
    if not ok:
        return False, f"Boot healthcheck failed: {msg}"

    ok, msg = check_smoke_cmd(str(deploy_cfg.get("smoke_cmd") or ""))
    if not ok:
        return False, msg

    logs = fetch_runtime_logs(cfg)
    if logs:
        sig = extract_error_signature(issue_title)
        ok, msg = sweep_logs_for_regression(logs, error_signature=sig)
        if not ok:
            return False, msg

    if source == "sentry" and external_id:
        hits = check_sentry_recurrence(cfg, external_id, deployed_sha, since_iso)
        if hits > 0:
            return False, f"Sentry still saw {hits} event(s) in {deployed_sha[:7]}"
    elif source == "datadog" and external_id:
        hits = check_datadog_recurrence(cfg, external_id)
        if hits > 0:
            return False, f"Datadog monitor {external_id} is still in Alert state"

    return True, "clean"


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def count_prior_attempts(issue_data: dict[str, Any]) -> int:
    highest = 1
    for lbl in issue_data.get("labels") or []:
        name = str(lbl.get("name") or "")
        if name.startswith("attempt-") and name[8:].isdigit():
            highest = max(highest, int(name[8:]))
    return highest


def run_verify_loop(issue_num: str, deployed_sha: str) -> int:
    cfg = load_config()
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    deploy_cfg = cfg.get("deploy", {})
    window_min = int(deploy_cfg.get("verify_window_minutes") or 15)
    poll_sec = max(15, int(deploy_cfg.get("verify_poll_seconds") or 120))
    auto_close = bool(deploy_cfg.get("auto_close_after_verify", True))

    issue_data = json.loads(gh("issue", "view", issue_num, "--json", "title,body,labels,url"))
    issue_title = str(issue_data.get("title") or "")
    marker = parse_issue_marker(issue_data.get("body") or "")
    source, external_id = marker if marker else (str(cfg.get("source", {}).get("type") or "generic"), "")

    prior_rate: float | None = None
    if source == "sentry" and external_id:
        try:
            prior_rate = check_sentry_rate_per_hour(external_id)
        except Exception as exc:  # noqa: BLE001
            print(f"[verify] could not fetch Sentry baseline rate: {exc}", file=sys.stderr)

    mode, mode_reason = classify_verifiability(
        source=source,
        prior_rate_per_hour=prior_rate,
        window_minutes=window_min,
        has_smoke_cmd=bool((deploy_cfg.get("smoke_cmd") or "").strip()),
        has_log_cmd=bool((deploy_cfg.get("log_cmd") or "").strip()),
    )
    print(f"[verify] mode={mode} ({mode_reason})", file=sys.stderr)

    start = dt.datetime.now(dt.timezone.utc)
    since_iso = start.isoformat().replace("+00:00", "Z")
    deadline = time.monotonic() + (window_min * 60 if mode == "active" else 0)

    checks = 0
    while True:
        checks += 1
        ok, reason = run_single_pass(
            cfg,
            source=source,
            external_id=external_id,
            issue_title=issue_title,
            deployed_sha=deployed_sha,
            since_iso=since_iso,
        )
        print(f"[verify check #{checks}] ok={ok} reason={reason}", file=sys.stderr)
        if not ok:
            attempts = count_prior_attempts(issue_data)
            max_attempts = int(cfg.get("policy", {}).get("max_fix_attempts") or 2)
            print("status=failed")
            print(f"reason={reason}")
            print(f"next_attempt={attempts + 1}")
            print(f"should_retry={'true' if attempts < max_attempts else 'false'}")
            return 0

        remaining = deadline - time.monotonic()
        if mode != "active" or remaining <= 0:
            break
        time.sleep(min(poll_sec, remaining))

    done_iso = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
    watermark = make_verified_marker(deployed_sha, done_iso)
    owner = get_owner(cfg)
    ping = f"@{owner} " if owner else ""
    username = cfg.get("notify", {}).get("username", "Agentic SRE")

    if mode == "active":
        note = (
            f"✅ {ping}**Verified in prod** (`{deployed_sha[:7]}`): "
            f"0 regressions across {checks} check(s) ({mode_reason}).\n\n{watermark}"
        )
        gh("issue", "comment", issue_num, "--body", note)
        gh("issue", "edit", issue_num, "--add-label", "verified")
        if auto_close:
            gh("issue", "close", issue_num)
        notify_all(f"**Incident #{issue_num}** ({repo})\n{note.splitlines()[0]}", issue_url=issue_data.get("url") or "", repo=repo, username=username)
        print("status=verified")
    else:
        note = (
            f"🕒 **Deploy `{deployed_sha[:7]}` is healthy** ({mode_reason}). "
            "Treating as fixed for now under `watching-recurrence` and will automatically reopen if a newer error arrives.\n\n"
            f"{watermark}"
        )
        gh("issue", "comment", issue_num, "--body", note)
        gh("issue", "edit", issue_num, "--add-label", "watching-recurrence")
        if auto_close:
            gh("issue", "close", issue_num)
        notify_all(f"**Incident #{issue_num}** ({repo})\n{note.splitlines()[0]}", issue_url=issue_data.get("url") or "", repo=repo, username=username)
        print("status=watching")
    return 0
