"""Host-agnostic deploy matcher: finds incident fix PRs now live in deployed SHA.

Works with ANY hosting provider (Vercel, Render, Railway, Fly, Cloudflare, AWS,
GitHub Actions) because it only relies on Git ancestry (`git merge-base --is-ancestor`)
and merged GitHub PR bodies carrying `Incident: #<n>`.
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any

from config import load_config
from guardrails import extract_incident_numbers
from notify import notify_all

LABEL_INCIDENT = "incident"
LABEL_DEPLOYED = "fix-deployed"


def gh(*args: str) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def is_ancestor(commit: str, target_sha: str) -> bool:
    res = subprocess.run(["git", "merge-base", "--is-ancestor", commit, target_sha], capture_output=True)
    return res.returncode == 0


def find_deployed_incidents(
    open_issues: list[dict[str, Any]],
    merged_prs: list[dict[str, Any]],
    deployed_sha: str,
    ancestor_fn=is_ancestor,
) -> list[dict[str, int]]:
    """Pure matching logic (easy to unit-test without GitHub API calls)."""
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


def main() -> None:
    cfg = load_config()
    sha = os.environ["DEPLOYED_SHA"].strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    username = cfg.get("notify", {}).get("username", "Agentic SRE")

    open_issues = json.loads(
        gh("issue", "list", "--label", LABEL_INCIDENT, "--state", "open", "--limit", "100", "--json", "number,labels")
    )
    merged_prs = json.loads(
        gh("pr", "list", "--state", "merged", "--limit", "50", "--json", "number,body,mergeCommit")
    )
    found = find_deployed_incidents(open_issues, merged_prs, sha)

    for item in found:
        number = str(item["issue"])
        note = (
            f"🚀 **Fix deployed.** PR #{item['pr']} is live in `{sha[:7]}`. "
            "Running post-deploy verification..."
        )
        gh("issue", "edit", number, "--add-label", LABEL_DEPLOYED)
        gh("issue", "comment", number, "--body", note)
        notify_all(f"**Incident #{number}** ({repo})\n{note}", repo=repo, username=username)

    print("incidents=" + json.dumps(found))


if __name__ == "__main__":
    main()
