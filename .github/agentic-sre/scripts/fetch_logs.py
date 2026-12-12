"""Platform-agnostic read-only deploy & runtime log fetcher + log-sweep checker.

Used by BOTH:
- Fix Agent (`sre-fix.yml`): gives immediate context on recent deploys & runtime logs.
- Verification Agent (`verify_loop.py`): sweeps post-deploy logs for (a) recurrence
  of the original exception signature AND (b) any new unhandled crash spike!

Zero external dependencies (Python stdlib only).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
from typing import Any

from config import load_config

_CRASH_LINE_RE = re.compile(
    r"(?:Traceback \(most recent call last\)|UnhandledPromiseRejection|FATAL|PANIC:|"
    r"Internal Server Error|HTTP/\d\.\d\"\s+5\d\d|\b50[0234]\b.*error)",
    re.IGNORECASE,
)


def _http_get_json(url: str, token: str) -> Any:
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json", "User-Agent": "agentic-sre"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.load(resp)


def fetch_render_deploys(api_key: str, service_id: str) -> str:
    deploys = _http_get_json(f"https://api.render.com/v1/services/{service_id}/deploys?limit=5", api_key)
    lines = ["## Recent Render Deploys"]
    for item in deploys[:5]:
        d = item.get("deploy", item)
        commit = (d.get("commit") or {}).get("id", "")[:8]
        msg = ((d.get("commit") or {}).get("message") or "").splitlines()[0][:80]
        lines.append(f"- `{d.get('status')}` commit `{commit}` ({d.get('createdAt', '')}) — {msg}")
    return "\n".join(lines)


def fetch_vercel_deploys(token: str, project_id: str) -> str:
    q = urllib.parse.urlencode({"projectId": project_id, "target": "production", "limit": 5})
    data = _http_get_json(f"https://api.vercel.com/v6/deployments?{q}", token)
    lines = ["## Recent Vercel Production Deployments"]
    for d in (data.get("deployments") or [])[:5]:
        sha = ((d.get("meta") or {}).get("githubCommitSha") or "")[:8]
        msg = ((d.get("meta") or {}).get("githubCommitMessage") or "").splitlines()[0][:80]
        lines.append(f"- `{d.get('state')}` commit `{sha}` ({d.get('url', '')}) — {msg}")
    return "\n".join(lines)


def fetch_runtime_logs(cfg: dict[str, Any]) -> str:
    """Pull recent runtime logs via configured `deploy.log_cmd` (works for Render/Vercel/Fly/AWS/etc.)."""
    log_cmd = (cfg.get("deploy", {}).get("log_cmd") or "").strip()
    if not log_cmd:
        return ""
    res = subprocess.run(log_cmd, shell=True, capture_output=True, text=True, timeout=45)
    return (res.stdout or res.stderr or "").strip()


def extract_error_signature(issue_title: str) -> str:
    """Extract a recognizable error class / token from an incident title for log matching."""
    cleaned = re.sub(r"^\[[^\]]+\]\s*", "", issue_title or "").strip()
    cleaned = re.sub(r"^[A-Z][A-Z0-9_-]{1,20}-\d+:\s*", "", cleaned).strip()
    # Prefer exception class like `KeyError`, `TypeError`, `NullPointerException`
    exc_match = re.search(r"\b([A-Za-z0-9_]*(?:Error|Exception|Panic|Fault))\b", cleaned)
    if exc_match:
        return exc_match.group(1)
    return cleaned[:60]


def sweep_logs_for_regression(logs: str, error_signature: str = "", crash_threshold: int = 3) -> tuple[bool, str]:
    """Scan post-deploy runtime logs for BOTH exact-bug recurrence and collateral crash spikes."""
    if not logs.strip():
        return True, "no logs to inspect"
    lines = logs.splitlines()

    if error_signature and len(error_signature) >= 5:
        sig_lower = error_signature.lower()
        sig_hits = [ln for ln in lines if sig_lower in ln.lower()]
        if sig_hits:
            return False, f"Original error `{error_signature}` recurred in prod logs ({len(sig_hits)} line(s)): {sig_hits[0][:140]}"

    crash_hits = [ln for ln in lines if _CRASH_LINE_RE.search(ln)]
    if len(crash_hits) >= crash_threshold:
        return False, f"New post-deploy crash spike in prod logs ({len(crash_hits)} error lines): {crash_hits[0][:140]}"

    return True, f"prod logs clean ({len(lines)} lines scanned)"


def fetch_git_context(limit: int = 12) -> str:
    res = subprocess.run(["git", "log", f"-n{limit}", "--oneline", "--stat"], capture_output=True, text=True)
    if res.returncode != 0:
        return ""
    return "## Recent Git History\n```text\n" + res.stdout.strip()[:3000] + "\n```"


def main() -> None:
    cfg = load_config()
    sections: list[str] = []

    git_ctx = fetch_git_context()
    if git_ctx:
        sections.append(git_ctx)

    render_key = (os.environ.get("RENDER_API_KEY") or "").strip()
    render_svc = (os.environ.get("RENDER_SERVICE_ID") or "").strip()
    if render_key and render_svc:
        try:
            sections.append(fetch_render_deploys(render_key, render_svc))
        except Exception as exc:  # noqa: BLE001
            print(f"[fetch_logs] Render fetch failed: {exc}", file=sys.stderr)

    vercel_tok = (os.environ.get("VERCEL_TOKEN") or "").strip()
    vercel_proj = (os.environ.get("VERCEL_PROJECT_ID") or "").strip()
    if vercel_tok and vercel_proj:
        try:
            sections.append(fetch_vercel_deploys(vercel_tok, vercel_proj))
        except Exception as exc:  # noqa: BLE001
            print(f"[fetch_logs] Vercel fetch failed: {exc}", file=sys.stderr)

    try:
        logs = fetch_runtime_logs(cfg)
        if logs:
            sections.append(f"## Recent Runtime Logs\n```text\n{logs[:3000]}\n```")
    except Exception as exc:  # noqa: BLE001
        print(f"[fetch_logs] log_cmd failed: {exc}", file=sys.stderr)

    print("\n\n".join(sections))


if __name__ == "__main__":
    main()
