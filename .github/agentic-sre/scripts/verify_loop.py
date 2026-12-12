"""4-layer honest post-deploy verifier ($0 LLM cost on clean/watching outcomes).

Never fakes `✅ Verified` off a bare `/health` 200. Instead runs 4 honest layers:
  1. Exact-bug recurrence check (Sentry / Datadog): distinguishes frequent bugs
     (expected >=3 events in window -> actively verifiable!) from rare/scheduled
     bugs (e.g. runs every Thursday -> cannot prove in 15m!).
  2. Post-deploy runtime log sweep (`deploy.log_cmd`): checks BOTH original error
     signature AND new collateral crash spikes!
  3. Targeted read-only smoke/repro command (`deploy.smoke_cmd`): actively verifies
     real user paths / endpoints.
  4. Boot check (`deploy.healthcheck_url`): catches startup crashes ONLY (never
     claims a subtle bug is verified by itself).

Outputs 3 honest automatic outcomes:
  - `status=verified` -> strong active proof (frequent bug dropped to 0, or smoke_cmd
                         + clean logs passed). Auto-closes GitHub issue if configured.
  - `status=watching` -> deploy & logs are healthy, but bug is too rare/scheduled to
                         prove immediately. Auto-closes with `watching-recurrence`
                         ("assumed fixed unless it comes back") — automatically reopens
                         and retries Fix Agent if it ever fires again!
  - `status=failed`   -> bug recurred, new log crash spike, smoke failed, or boot failed.
                         Wakes Verification Agent + loops back to Fix Agent (or pages human).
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

from config import get_owner, load_config
from fetch_logs import extract_error_signature, fetch_runtime_logs, sweep_logs_for_regression
from notify import notify_all
from sources import check_datadog_recurrence, check_sentry_rate_per_hour, check_sentry_recurrence, parse_issue_marker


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
    """Decide whether this bug can be actively proven right now or should auto-watch.

    Returns (mode, reason) where mode is:
      - `active`   -> enough signal to honestly emit `✅ Verified` if clean
      - `watching` -> bug is rare/scheduled/unprovable right now; verify boot+logs
                      once, then auto-close as `watching-recurrence`
    """
    if has_smoke_cmd:
        return "active", "targeted smoke_cmd configured"
    if source == "sentry" and prior_rate_per_hour is not None:
        expected = prior_rate_per_hour * (window_minutes / 60.0)
        if expected >= 3.0:
            return "active", f"frequent bug (~{expected:.1f} events expected in {window_minutes}m)"
        return "watching", f"low-frequency/scheduled bug (~{prior_rate_per_hour:.2f} events/hr; {window_minutes}m of silence cannot prove fix)"
    if source == "datadog":
        return "active", "Datadog monitor state check"
    if has_log_cmd:
        return "watching", "runtime log sweep checks deploy health, but rare bugs stay armed for recurrence"
    return "watching", "no high-frequency error feed or smoke_cmd; deploy checked and armed for recurrence"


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

    # Layer 4 (boot check): catch startup crash-loops first
    ok, msg = check_healthcheck(
        str(deploy_cfg.get("healthcheck_url") or ""),
        int(deploy_cfg.get("healthcheck_expected_status") or 200),
    )
    if not ok:
        return False, f"Boot healthcheck failed: {msg}"

    # Layer 3 (targeted read-only smoke/repro)
    ok, msg = check_smoke_cmd(str(deploy_cfg.get("smoke_cmd") or ""))
    if not ok:
        return False, msg

    # Layer 2 (runtime log sweep: original error + new collateral crash spike)
    logs = fetch_runtime_logs(cfg)
    if logs:
        sig = extract_error_signature(issue_title)
        ok, msg = sweep_logs_for_regression(logs, error_signature=sig)
        if not ok:
            return False, msg

    # Layer 1 (alert-source exact-bug recurrence)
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


def main() -> None:
    cfg = load_config()
    issue_num = os.environ["INCIDENT_ISSUE"].strip()
    deployed_sha = os.environ["DEPLOYED_SHA"].strip()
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
            max_attempts = int(cfg.get("agent", {}).get("max_fix_attempts") or 2)
            print("status=failed")
            print(f"reason={reason}")
            print(f"next_attempt={attempts + 1}")
            print(f"should_retry={'true' if attempts < max_attempts else 'false'}")
            return

        remaining = deadline - time.monotonic()
        if mode != "active" or remaining <= 0:
            break
        time.sleep(min(poll_sec, remaining))

    owner = get_owner(cfg)
    ping = f"@{owner} " if owner else ""
    username = cfg.get("notify", {}).get("username", "Agentic SRE")

    if mode == "active":
        note = (
            f"✅ {ping}**Verified in prod** (`{deployed_sha[:7]}`): "
            f"0 regressions across {checks} check(s) ({mode_reason})."
        )
        if auto_close:
            note += " Auto-closing — will automatically reopen & retry if this bug ever recurs."
        gh("issue", "comment", issue_num, "--body", note)
        gh("issue", "edit", issue_num, "--add-label", "verified")
        if auto_close:
            gh("issue", "close", issue_num)
        notify_all(f"**Incident #{issue_num}** ({repo})\n{note}", issue_url=issue_data.get("url") or "", repo=repo, username=username)
        print("status=verified")
    else:
        note = (
            f"🕒 **Deploy `{deployed_sha[:7]}` is healthy** (logs/boot clean), "
            f"but this issue cannot be proven immediately ({mode_reason}). "
            "Treating as fixed for now and auto-closing under `watching-recurrence` — "
            "if it fires again in prod, Agentic SRE will automatically reopen and retry."
        )
        gh("issue", "comment", issue_num, "--body", note)
        gh("issue", "edit", issue_num, "--add-label", "watching-recurrence")
        if auto_close:
            gh("issue", "close", issue_num)
        notify_all(f"**Incident #{issue_num}** ({repo})\n{note}", issue_url=issue_data.get("url") or "", repo=repo, username=username)
        print("status=watching")


if __name__ == "__main__":
    main()
