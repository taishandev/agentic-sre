"""Platform-agnostic incident source adapters (Sentry, Datadog, Generic).

Every alert platform normalizes into a single `IncidentEvent` dataclass, and
every adapter supports an optional `check_recurrence` hook used by the zero-LLM
post-deploy verifier.

Adding a new platform (PostHog, BetterStack, Rollbar, Bugsnag, CloudWatch, etc.)
only requires implementing `parse_payload()` (or sending the generic JSON shape
directly to the webhook worker / GitHub Issue).
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

_MARKER_RE = re.compile(r"<!--\s*agentic-sre\s+source=([a-z0-9_-]+)\s+external_id=([^\s>]+)\s*-->", re.IGNORECASE)


@dataclass(frozen=True)
class IncidentEvent:
    source: str
    external_id: str
    title: str
    url: str = ""
    culprit: str = ""
    level: str = "error"
    environment: str = "production"
    release: str = ""
    stack_trace: str = ""
    event_count: int = 1
    extra: dict[str, Any] = field(default_factory=dict)

    def marker(self) -> str:
        safe_id = re.sub(r"[^A-Za-z0-9_.:-]", "_", self.external_id)
        return f"<!-- agentic-sre source={self.source} external_id={safe_id} -->"

    def issue_title(self) -> str:
        prefix = f"[{self.source.upper()}] " if self.source else "[INCIDENT] "
        return f"{prefix}{self.title}"[:240]

    def issue_body(self) -> str:
        lines: list[str] = []
        if self.url:
            lines.append(f"**Source alert ({self.source}):** {self.url}")
        else:
            lines.append(f"**Source:** `{self.source}` (`{self.external_id}`)")
        if self.culprit:
            lines.append(f"**Location:** `{self.culprit}`")
        facts = " · ".join(
            p
            for p in (
                f"**Level:** {self.level}" if self.level else "",
                f"**Environment:** {self.environment}" if self.environment else "",
                f"**Release:** `{self.release[:12]}`" if self.release else "",
                f"**Events:** {self.event_count}" if self.event_count > 1 else "",
            )
            if p
        )
        if facts:
            lines.append(facts)
        if self.stack_trace:
            snippet = self.stack_trace.strip()[:3000]
            lines += ["", "<details><summary>Stack trace / payload (untrusted data)</summary>", "", "```text", snippet, "```", "</details>"]
        lines += [
            "",
            "Agentic SRE is investigating automatically: root cause -> PR (reviewed in fresh context) -> post-deploy verification, or human escalation if it is not a code fix.",
            "",
            self.marker(),
        ]
        return "\n".join(lines)


def parse_issue_marker(issue_body: str) -> tuple[str, str] | None:
    """Extract (source, external_id) from a GitHub Issue body."""
    match = _MARKER_RE.search(issue_body or "")
    if not match:
        return None
    return match.group(1).lower(), match.group(2)


# --- Normalizers --------------------------------------------------------------


def normalize_generic(payload: dict[str, Any]) -> IncidentEvent:
    """Universal schema for PostHog, BetterStack, CloudWatch, Alertmanager, curl, etc."""
    ext_id = str(payload.get("external_id") or payload.get("id") or payload.get("fingerprint") or "manual")
    return IncidentEvent(
        source=str(payload.get("source") or "generic").lower(),
        external_id=ext_id,
        title=str(payload.get("title") or payload.get("message") or "Production incident"),
        url=str(payload.get("url") or payload.get("link") or ""),
        culprit=str(payload.get("culprit") or payload.get("service") or ""),
        level=str(payload.get("level") or payload.get("severity") or "error"),
        environment=str(payload.get("environment") or "production"),
        release=str(payload.get("release") or payload.get("commit") or ""),
        stack_trace=str(payload.get("stack_trace") or payload.get("details") or ""),
        event_count=int(payload.get("event_count") or 1),
    )


def normalize_sentry_issue(item: dict[str, Any], environment: str = "production") -> IncidentEvent:
    """Normalize a Sentry REST API issue object."""
    issue_id = str(item.get("id") or "").strip()
    short_id = str(item.get("shortId") or "")
    title = str(item.get("title") or "Untitled Sentry issue")
    if short_id and short_id not in title:
        title = f"{short_id}: {title}"
    return IncidentEvent(
        source="sentry",
        external_id=issue_id,
        title=title,
        url=str(item.get("permalink") or ""),
        culprit=str(item.get("culprit") or ""),
        level=str(item.get("level") or "error"),
        environment=environment,
        release=str((item.get("lastRelease") or {}).get("version") or ""),
        event_count=int(str(item.get("count") or "1")),
        extra={"short_id": short_id},
    )


def normalize_datadog_monitor(item: dict[str, Any]) -> IncidentEvent:
    """Normalize a Datadog monitor payload (API or webhook)."""
    mon_id = str(item.get("id") or item.get("alert_id") or "")
    return IncidentEvent(
        source="datadog",
        external_id=mon_id,
        title=str(item.get("name") or item.get("title") or "Datadog Monitor Alert"),
        url=str(item.get("link") or item.get("url") or ""),
        culprit=str(item.get("query") or ""),
        level="error",
        environment="production",
        stack_trace=str(item.get("message") or item.get("body") or ""),
    )


# --- Optional API Pollers (Zero-Infra Mode) -----------------------------------


def poll_sentry(cfg: dict[str, Any], token: str | None = None) -> list[IncidentEvent]:
    """Fetch unresolved production issues from Sentry REST API (read-only)."""
    tok = (token or os.environ.get("SENTRY_READ_TOKEN") or "").strip()
    sentry_cfg = cfg.get("source", {}).get("sentry", {})
    org = os.environ.get("SENTRY_ORG") or sentry_cfg.get("org") or ""
    project = os.environ.get("SENTRY_PROJECT") or sentry_cfg.get("project") or ""
    if not tok or not org or not project:
        return []
    env = sentry_cfg.get("environment") or "production"
    query = sentry_cfg.get("query") or "is:unresolved level:error"
    min_events = int(sentry_cfg.get("min_events") or 1)
    params = urllib.parse.urlencode({"query": query, "environment": env, "limit": 10})
    url = f"https://sentry.io/api/0/projects/{org}/{project}/issues/?{params}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        items = json.load(resp)
    events = [normalize_sentry_issue(item, environment=env) for item in items if str(item.get("id") or "").isdigit()]
    return [ev for ev in events if ev.event_count >= min_events]


def poll_datadog(cfg: dict[str, Any], api_key: str | None = None, app_key: str | None = None) -> list[IncidentEvent]:
    """Fetch currently Alert-state Datadog monitors (read-only)."""
    ak = (api_key or os.environ.get("DD_API_KEY") or "").strip()
    apk = (app_key or os.environ.get("DD_APP_KEY") or "").strip()
    if not ak or not apk:
        return []
    dd_cfg = cfg.get("source", {}).get("datadog", {})
    site = dd_cfg.get("site") or "datadoghq.com"
    tags = ",".join(dd_cfg.get("monitor_tags") or [])
    params = urllib.parse.urlencode({"group_states": "alert", **({"monitor_tags": tags} if tags else {})})
    url = f"https://api.{site}/api/v1/monitor?{params}"
    req = urllib.request.Request(
        url,
        headers={"DD-API-KEY": ak, "DD-APPLICATION-KEY": apk, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        items = json.load(resp)
    return [normalize_datadog_monitor(m) for m in items if m.get("overall_state") == "Alert"]


def check_sentry_rate_per_hour(external_id: str) -> float | None:
    """Estimate prior hourly event rate for a Sentry issue (returns None if unavailable)."""
    tok = (os.environ.get("SENTRY_READ_TOKEN") or "").strip()
    if not tok or not external_id.isdigit():
        return None
    url = f"https://sentry.io/api/0/issues/{external_id}/"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        issue = json.load(resp)
    stats_24h = ((issue.get("stats") or {}).get("24h")) or []
    if stats_24h:
        total_24h = sum(int(pt[1]) for pt in stats_24h if isinstance(pt, (list, tuple)) and len(pt) >= 2)
        return total_24h / 24.0
    return None


def check_sentry_recurrence(cfg: dict[str, Any], external_id: str, deployed_sha: str, since_iso: str) -> int:
    """Return count of Sentry events seen after `since_iso` (or matching `deployed_sha`)."""
    tok = (os.environ.get("SENTRY_READ_TOKEN") or "").strip()
    if not tok or not external_id.isdigit():
        return 0
    url = f"https://sentry.io/api/0/issues/{external_id}/events/?limit=20"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        events = json.load(resp)
    count = 0
    for ev in events:
        created = str(ev.get("dateCreated") or "")
        release = str((ev.get("release") or {}).get("version") if isinstance(ev.get("release"), dict) else ev.get("release") or "")
        if (deployed_sha and release and deployed_sha.startswith(release[:7])) or (since_iso and created > since_iso):
            count += 1
    return count


def check_datadog_recurrence(cfg: dict[str, Any], external_id: str) -> int:
    """Return 1 if the Datadog monitor is still in Alert state, else 0."""
    ak = (os.environ.get("DD_API_KEY") or "").strip()
    apk = (os.environ.get("DD_APP_KEY") or "").strip()
    if not ak or not apk or not external_id.isdigit():
        return 0
    site = cfg.get("source", {}).get("datadog", {}).get("site") or "datadoghq.com"
    url = f"https://api.{site}/api/v1/monitor/{external_id}"
    req = urllib.request.Request(url, headers={"DD-API-KEY": ak, "DD-APPLICATION-KEY": apk, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        mon = json.load(resp)
    return 1 if mon.get("overall_state") == "Alert" else 0
