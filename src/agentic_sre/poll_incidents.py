"""Zero-infra incident poller with infinite-reopen-loop protection.

Critical fix: if a GitHub incident issue was closed under `verified` or
`watching-recurrence` (while Sentry's issue is still unresolved), ONLY reopen it
when the external alert's `last_seen` timestamp is STRICTLY NEWER than the
`<!-- agentic-sre-verified sha=... at=... -->` watermark (or its release matches
the deployed fix SHA). Otherwise skip — zero infinite reopen loops!
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from typing import Any

from agentic_sre.config import get_owner, load_config
from agentic_sre.sources import (
    IncidentEvent,
    is_newer_than,
    parse_issue_marker,
    parse_latest_verified_marker,
    poll_datadog,
    poll_sentry,
)

LABEL_INCIDENT = "incident"
LABEL_AGENT_FIX = "agent-fix"
LABEL_NEEDS_HUMAN = "needs-human"


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def ensure_labels() -> None:
    labels = [
        (LABEL_INCIDENT, "d93f0b", "Production incident tracked by Agentic SRE"),
        (LABEL_AGENT_FIX, "635bff", "Fix Agent currently investigating"),
        ("fix-deployed", "0e8a16", "Fix PR merged and live in production"),
        ("verified", "1d76db", "Verified clean in production"),
        ("watching-recurrence", "fbca04", "Auto-closed after deploy; reopens automatically if error recurs"),
        (LABEL_NEEDS_HUMAN, "b60205", "Escalated for human action"),
    ]
    for name, color, desc in labels:
        subprocess.run(
            ["gh", "label", "create", name, "--color", color, "--description", desc, "--force"],
            capture_output=True,
            text=True,
        )


def list_recent_incidents() -> list[dict[str, Any]]:
    raw = gh(
        "issue",
        "list",
        "--label",
        LABEL_INCIDENT,
        "--state",
        "all",
        "--limit",
        "100",
        "--json",
        "number,state,body,labels,createdAt,updatedAt,comments",
    )
    return json.loads(raw)


def count_started_last_hour(issues: list[dict[str, Any]], now: dt.datetime | None = None) -> int:
    now = now or dt.datetime.now(dt.timezone.utc)
    cutoff = now - dt.timedelta(hours=1)
    count = 0
    for issue in issues:
        created = str(issue.get("createdAt") or "")
        if not created:
            continue
        ts = dt.datetime.fromisoformat(created.replace("Z", "+00:00"))
        if ts >= cutoff:
            count += 1
    return count


def find_existing_issue(issues: list[dict[str, Any]], event: IncidentEvent) -> dict[str, Any] | None:
    target = (event.source.lower(), event.external_id)
    for issue in issues:
        if parse_issue_marker(issue.get("body") or "") == target:
            return issue
    return None


def should_reopen_closed_issue(issue: dict[str, Any], event: IncidentEvent) -> bool:
    """Prevent infinite reopen loops when GitHub issue closed but Sentry stayed unresolved.

    Only reopen a closed verified/watching issue when the external alert has new
    activity (`event.last_seen`) strictly AFTER the verification watermark (or
    matching the deployed fix SHA).
    """
    labels = {str(lbl.get("name") or "") for lbl in (issue.get("labels") or [])}
    comment_blob = "\n".join(str(c.get("body") or "") for c in (issue.get("comments") or []))
    watermark = parse_latest_verified_marker((issue.get("body") or "") + "\n" + comment_blob)
    if watermark is not None:
        verified_sha, verified_at = watermark
        if event.last_seen:
            return is_newer_than(event.last_seen, verified_at)
        if event.release and verified_sha and event.release.startswith(verified_sha[:7]):
            return True
        return False

    # No watermark found: if closed by human/older workflow, compare against updatedAt
    if {"verified", "watching-recurrence"} & labels:
        return is_newer_than(event.last_seen, str(issue.get("updatedAt") or ""))
    return is_newer_than(event.last_seen, str(issue.get("updatedAt") or ""))


def run_poll() -> int:
    cfg = load_config()
    src_type = str(cfg.get("source", {}).get("type") or "generic").lower()
    if src_type == "sentry":
        events = poll_sentry(cfg)
    elif src_type == "datadog":
        events = poll_datadog(cfg)
    else:
        print(f"source.type={src_type!r} uses direct GitHub Issues or webhooks; nothing to poll.")
        return 0

    if not events:
        print("No active alerts found.")
        return 0

    ensure_labels()
    existing = list_recent_incidents()
    max_per_hour = int(cfg.get("policy", {}).get("max_incidents_per_hour") or 3)
    owner = get_owner(cfg)
    owner_ping = f"@{owner} " if owner else ""
    recent_count = count_started_last_hour(existing)

    for ev in events:
        found = find_existing_issue(existing, ev)
        if found and found.get("state") == "OPEN":
            print(f"Skipping already-open incident #{found['number']} ({ev.source}:{ev.external_id})")
            continue

        if found and found.get("state") == "CLOSED":
            if not should_reopen_closed_issue(found, ev):
                print(f"Skipping closed incident #{found['number']} (no new events after verified watermark)")
                continue
            number = str(found["number"])
            gh("issue", "reopen", number)
            for lbl in ("fix-deployed", "verified", "watching-recurrence"):
                subprocess.run(["gh", "issue", "edit", number, "--remove-label", lbl], capture_output=True)
            gh("issue", "comment", number, "--body", f"⚠️ **Regressed** (last seen `{ev.last_seen}` in `{ev.release or 'latest'}`). Reopening.")
            reason = "regressed"
        else:
            out = gh(
                "issue",
                "create",
                "--title",
                ev.issue_title(),
                "--body",
                ev.issue_body(),
                "--label",
                LABEL_INCIDENT,
            ).strip()
            number = out.rstrip("/").split("/")[-1]
            reason = "new"

        if recent_count >= max_per_hour:
            gh("issue", "edit", number, "--add-label", LABEL_NEEDS_HUMAN)
            gh(
                "issue",
                "comment",
                number,
                "--body",
                f"🙋 {owner_ping}Storm cap reached ({recent_count} incidents in the last hour). "
                f"Start manually if needed: `gh workflow run sre-fix.yml -f issue={number}`",
            )
            print(f"Incident #{number} escalated (storm cap)")
            continue

        recent_count += 1
        gh("issue", "edit", number, "--add-label", LABEL_AGENT_FIX)
        gh(
            "workflow",
            "run",
            "sre-fix.yml",
            "-f",
            f"issue={number}",
            "-f",
            "attempt=1",
            "-f",
            f"reason={reason}",
        )
        print(f"Dispatched sre-fix.yml for incident #{number} ({reason})")
    return 0
