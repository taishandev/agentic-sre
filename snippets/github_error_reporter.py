"""Zero-vendor production error reporter for Python (no Sentry/Datadog required).

Drop this 45-line helper into FastAPI, Flask, Django, or any worker when you
don't have Sentry/Datadog yet. Uncaught errors open a GitHub Issue labeled
`incident` (which wakes Agentic SRE immediately), with in-memory dedup so a
crash loop won't flood your repo.

Requires two env vars in production:
  GITHUB_REPO="your-org/your-repo"
  GITHUB_INCIDENT_TOKEN="github_pat_..."  # Fine-grained PAT with `issues: write` ONLY
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import traceback
import urllib.request

_SEEN: dict[str, float] = {}
_COOLDOWN_SECONDS = 1800  # 30 minutes per unique fingerprint


def fingerprint(exc: BaseException, location: str = "") -> str:
    raw = f"{type(exc).__name__}:{location}:{str(exc)[:120]}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def report_incident(exc: BaseException, *, location: str = "", release: str = "") -> bool:
    """Open an `incident` GitHub Issue for `exc` unless recently reported."""
    repo = (os.environ.get("GITHUB_REPO") or "").strip()
    token = (os.environ.get("GITHUB_INCIDENT_TOKEN") or "").strip()
    if not repo or not token:
        return False

    fp = fingerprint(exc, location)
    now = time.monotonic()
    if now - _SEEN.get(fp, 0.0) < _COOLDOWN_SECONDS:
        return False
    _SEEN[fp] = now

    trace = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[:3000]
    body = (
        f"**Source:** `self-reporter` (`{fp}`)\n"
        + (f"**Location:** `{location}`\n" if location else "")
        + (f"**Release:** `{release[:12]}`\n" if release else "")
        + f"\n<details><summary>Stack trace (untrusted data)</summary>\n\n```text\n{trace}\n```\n</details>\n\n"
        + f"<!-- agentic-sre source=self-reporter external_id={fp} -->"
    )
    payload = {
        "title": f"[PROD] {type(exc).__name__}: {str(exc)[:160]}",
        "body": body,
        "labels": ["incident"],
    }
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/issues",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
            "User-Agent": "agentic-sre-reporter",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=10):
        return True
