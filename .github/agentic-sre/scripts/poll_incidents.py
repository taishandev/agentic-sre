"""Zero-infra incident poller (no server, no database).

Uses GitHub Issues + labels as the entire state machine:
- Polls the configured source (`sentry` or `datadog`; `generic` relies on issues/webhooks).
- Deduplicates against existing open/closed GitHub issues via `<!-- agentic-sre ... -->`.
- Enforces `agent.max_incidents_per_hour` (anti-storm cap) before starting Fix Agent.
- Dispatches `.github/workflows/sre-fix.yml` for each newly opened/reopened incident.
"""

from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
from typing import Any

from config import get_owner, load_config
from sources import IncidentEvent, parse_issue_marker, poll_datadog, poll_sentry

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
        "number,state,body,labels,createdAt,updatedAt",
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
        parsed = parse_issue_marker(issue.get("body") or "")
        if parsed == target:
            return issue
    return None


def main() -> None:
    cfg = load_config()
    src_type = str(cfg.get("source", {}).get("type") or "generic").lower()
    if src_type == "sentry":
        events = poll_sentry(cfg)
    elif src_type == "datadog":
        events = poll_datadog(cfg)
    else:
        print(f"source.type={src_type!r} uses direct GitHub Issues or webhooks; nothing to poll.")
        return

    if not events:
        print("No active alerts found.")
        return

    ensure_labels()
    existing = list_recent_incidents()
    max_per_hour = int(cfg.get("agent", {}).get("max_incidents_per_hour") or 3)
    owner = get_owner(cfg)
    owner_ping = f"@{owner} " if owner else ""
    recent_count = count_started_last_hour(existing)

    for ev in events:
        found = find_existing_issue(existing, ev)
        if found and found.get("state") == "OPEN":
            print(f"Skipping already-open incident #{found['number']} ({ev.source}:{ev.external_id})")
            continue

        if found and found.get("state") == "CLOSED":
            number = str(found["number"])
            gh("issue", "reopen", number)
            gh("issue", "edit", number, "--remove-label", "fix-deployed")
            gh("issue", "comment", number, "--body", f"⚠️ **Regressed** in `{ev.release or 'latest'}`. Reopening incident.")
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


if __name__ == "__main__":
    main()
