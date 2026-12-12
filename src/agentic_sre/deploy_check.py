"""Host-agnostic deploy readiness waiter & incident-PR matcher.

Fixes the Render / async-deploy race condition:
Before checking production on a `push` deploy, optionally waits until EVERY
configured Render service (via `RENDER_API_KEY` + `RENDER_SERVICE_IDS`) or
custom `deploy.ready_cmd` confirms `DEPLOYED_SHA` is actually LIVE!
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from typing import Any

from agentic_sre.config import load_config
from agentic_sre.guardrails import extract_incident_numbers
from agentic_sre.notify import notify_all

LABEL_INCIDENT = "incident"
LABEL_DEPLOYED = "fix-deployed"


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def is_ancestor(commit: str, target_sha: str) -> bool:
    res = subprocess.run(["git", "merge-base", "--is-ancestor", commit, target_sha], capture_output=True)
    return res.returncode == 0


def _render_service_live_on_sha(service_id: str, api_key: str, target_sha: str) -> bool:
    req = urllib.request.Request(
        f"https://api.render.com/v1/services/{service_id}/deploys?limit=1",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        items = json.load(resp)
    if not items:
        return False
    d = items[0].get("deploy", items[0])
    status = str(d.get("status") or "")
    commit_id = str((d.get("commit") or {}).get("id") or "")
    return status == "live" and commit_id.startswith(target_sha[:12])


def wait_until_deploy_live(cfg: dict[str, Any], target_sha: str, max_wait_seconds: int = 600) -> bool:
    """Wait for Render services (or `deploy.ready_cmd`) to report `target_sha` live."""
    render_key = (os.environ.get("RENDER_API_KEY") or "").strip()
    render_ids = [s.strip() for s in (os.environ.get("RENDER_SERVICE_IDS") or os.environ.get("RENDER_SERVICE_ID") or "").split(",") if s.strip()]
    ready_cmd = (cfg.get("deploy", {}).get("ready_cmd") or "").strip()
    if not (render_key and render_ids) and not ready_cmd:
        return True

    deadline = time.monotonic() + max_wait_seconds
    while True:
        ready = True
        if render_key and render_ids:
            try:
                ready = all(_render_service_live_on_sha(sid, render_key, target_sha) for sid in render_ids)
            except Exception as exc:  # noqa: BLE001
                print(f"[deploy-check] Render check error: {exc}", file=sys.stderr)
                ready = False
        if ready and ready_cmd:
            env = {**os.environ, "DEPLOYED_SHA": target_sha}
            ready = subprocess.run(ready_cmd, shell=True, env=env, capture_output=True).returncode == 0
        if ready:
            return True
        if time.monotonic() >= deadline:
            print(f"[deploy-check] Timed out waiting for {target_sha[:7]} to go live.", file=sys.stderr)
            return False
        time.sleep(20)


def find_deployed_incidents(
    open_issues: list[dict[str, Any]],
    merged_prs: list[dict[str, Any]],
    deployed_sha: str,
    ancestor_fn=is_ancestor,
) -> list[dict[str, int]]:
    waiting = {
        int(issue["number"])
        for issue in open_issues
        if LABEL_DEPLOYED not in {lbl["name"] for lbl in (issue.get("labels") or [])}
    }
    found: list[dict[str, int]] = []
    if not waiting:
        return found
    for pr in merged_prs:
        merge_oid = (pr.get("mergeCommit") or {}).get("oid")
        if not merge_oid or not ancestor_fn(merge_oid, deployed_sha):
            continue
        for inc_num in extract_incident_numbers(pr.get("body") or ""):
            if inc_num in waiting:
                waiting.discard(inc_num)
                found.append({"issue": inc_num, "pr": int(pr["number"])})
    return found


def run_deploy_check(sha: str) -> int:
    cfg = load_config()
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    username = cfg.get("notify", {}).get("username", "Agentic SRE")

    if not wait_until_deploy_live(cfg, sha):
        print("incidents=[]")
        return 0

    open_issues = json.loads(
        gh("issue", "list", "--label", LABEL_INCIDENT, "--state", "open", "--limit", "100", "--json", "number,labels")
    )
    merged_prs = json.loads(
        gh("pr", "list", "--state", "merged", "--limit", "50", "--json", "number,body,mergeCommit")
    )
    found = find_deployed_incidents(open_issues, merged_prs, sha)

    for item in found:
        number = str(item["issue"])
        note = f"🚀 **Fix deployed.** PR #{item['pr']} is live in `{sha[:7]}`. Running post-deploy verification..."
        gh("issue", "edit", number, "--add-label", LABEL_DEPLOYED)
        gh("issue", "comment", number, "--body", note)
        notify_all(f"**Incident #{number}** ({repo})\n{note}", repo=repo, username=username)

    print("incidents=" + json.dumps(found))
    return 0
