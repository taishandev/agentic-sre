"""Multi-channel incident notifier: Slack, Discord, PagerDuty, or Generic webhook.

Zero external dependencies (Python stdlib only). Automatically fires for whichever
webhook/key secrets are configured in the environment.

Security hardening:
- Discord: sets `allowed_mentions: {"parse": []}` so attacker-controlled exception
  strings containing `@everyone` or `@here` can never mass-ping a server.
- Slack: neutralizes `<!channel>`, `<!here>`, `<!everyone>`, `<!subteam^...>`
  mentions in untrusted body text.
- PagerDuty: only pages on escalations (`severity="error"` or `escalate=True`)
  so routine PR updates never wake anyone up.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from typing import Any

_BODY_LIMIT = 1500
_SLACK_MENTION_RE = re.compile(r"<!(channel|here|everyone|subteam\^[^>]+)>", re.IGNORECASE)


def sanitize_slack(text: str) -> str:
    """Neutralize Slack broadcast mentions inside untrusted error/comment text."""
    return _SLACK_MENTION_RE.sub(r"[blocked-\1]", text)


def clip(text: str, limit: int = _BODY_LIMIT) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "..."


def _http_post_json(url: str, payload: dict[str, Any], user_agent: str = "agentic-sre") -> None:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "User-Agent": user_agent},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20):
        pass


def send_discord(message: str, username: str = "Agentic SRE", webhook_url: str | None = None) -> bool:
    url = (webhook_url or os.environ.get("DISCORD_WEBHOOK_URL") or "").strip()
    if not url:
        return False
    payload = {
        "content": message[:2000],
        "username": username,
        "allowed_mentions": {"parse": []},
    }
    _http_post_json(url, payload)
    return True


def send_slack(message: str, webhook_url: str | None = None) -> bool:
    url = (webhook_url or os.environ.get("SLACK_WEBHOOK_URL") or "").strip()
    if not url:
        return False
    payload = {"text": sanitize_slack(message)[:3500]}
    _http_post_json(url, payload)
    return True


def send_pagerduty(
    summary: str,
    dedup_key: str,
    source: str = "agentic-sre",
    severity: str = "error",
    url: str = "",
    routing_key: str | None = None,
) -> bool:
    key = (routing_key or os.environ.get("PAGERDUTY_ROUTING_KEY") or "").strip()
    if not key:
        return False
    payload: dict[str, Any] = {
        "routing_key": key,
        "event_action": "trigger",
        "dedup_key": dedup_key[:255],
        "payload": {
            "summary": summary[:1024],
            "source": source,
            "severity": severity,
        },
    }
    if url:
        payload["links"] = [{"href": url, "text": "View Incident on GitHub"}]
    _http_post_json("https://events.pagerduty.com/v2/enqueue", payload)
    return True


def send_generic(
    message: str,
    meta: dict[str, Any] | None = None,
    webhook_url: str | None = None,
) -> bool:
    url = (webhook_url or os.environ.get("GENERIC_WEBHOOK_URL") or "").strip()
    if not url:
        return False
    payload = {"text": message, "meta": meta or {}}
    _http_post_json(url, payload)
    return True


def notify_all(
    message: str,
    *,
    escalate: bool = False,
    dedup_key: str = "agentic-sre",
    issue_url: str = "",
    repo: str = "",
    username: str = "Agentic SRE",
) -> list[str]:
    """Dispatch notification across all configured channels. Returns sent channel names."""
    sent: list[str] = []
    for name, fn in (
        ("discord", lambda: send_discord(message, username=username)),
        ("slack", lambda: send_slack(message)),
        ("generic", lambda: send_generic(message, meta={"escalate": escalate, "repo": repo, "url": issue_url})),
    ):
        try:
            if fn():
                sent.append(name)
        except Exception as exc:  # noqa: BLE001
            print(f"[notify] {name} failed: {exc}", file=sys.stderr)

    if escalate:
        try:
            if send_pagerduty(
                summary=message.splitlines()[0] if message else "Agentic SRE escalation",
                dedup_key=dedup_key,
                source=repo or "agentic-sre",
                url=issue_url,
            ):
                sent.append("pagerduty")
        except Exception as exc:  # noqa: BLE001
            print(f"[notify] pagerduty failed: {exc}", file=sys.stderr)
    return sent


def format_github_event(event_name: str, event: dict[str, Any]) -> tuple[str | None, bool, str, str]:
    """Format a GitHub issues/issue_comment event.

    Returns (message, escalate, dedup_key, issue_url).
    """
    issue = event.get("issue") or {}
    number = issue.get("number")
    title = issue.get("title") or ""
    repo = (event.get("repository") or {}).get("full_name") or (event.get("repository") or {}).get("name") or ""
    issue_url = issue.get("html_url") or ""
    action = event.get("action") or ""
    dedup_key = f"{repo}#incident-{number}"
    label_prefix = f"**Incident #{number}** ({repo})"

    if event_name == "issues" and action == "opened":
        return f"🚨 **New incident #{number}** ({repo}) — {title}\n<{issue_url}>", False, dedup_key, issue_url

    if event_name == "issues" and action == "labeled":
        added = (event.get("label") or {}).get("name") or ""
        if added == "needs-human":
            return (
                f"🙋 **Human escalation on #{number}** ({repo}) — {title}\n<{issue_url}>",
                True,
                dedup_key,
                issue_url,
            )
        return None, False, dedup_key, issue_url

    if event_name == "issues" and action == "closed":
        return f"✅ {label_prefix} closed — {title}", False, dedup_key, issue_url

    if event_name == "issue_comment" and action == "created":
        comment = event.get("comment") or {}
        author = (comment.get("user") or {}).get("login") or "someone"
        body = clip(comment.get("body") or "")
        comment_url = comment.get("html_url") or issue_url
        escalate = "🙋" in body or "needs-human" in body.lower()
        return f"{label_prefix} · {author}\n{body}\n<{comment_url}>", escalate, dedup_key, comment_url

    return None, False, dedup_key, issue_url


def main() -> None:
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    event_name = os.environ.get("GITHUB_EVENT_NAME")
    if not event_path or not event_name:
        print("Missing GITHUB_EVENT_PATH or GITHUB_EVENT_NAME", file=sys.stderr)
        return
    with open(event_path, encoding="utf-8") as fh:
        event = json.load(fh)
    msg, escalate, dedup_key, url = format_github_event(event_name, event)
    if msg:
        repo = (event.get("repository") or {}).get("full_name") or ""
        notify_all(msg, escalate=escalate, dedup_key=dedup_key, issue_url=url, repo=repo)


if __name__ == "__main__":
    main()
