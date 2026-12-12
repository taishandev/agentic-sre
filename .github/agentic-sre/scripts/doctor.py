#!/usr/bin/env python3
"""Agentic SRE preflight doctor: verifies setup, secrets, healthcheck, and chat ping.

Never prints secret values — only checks secret names via `gh secret list`.
Zero external dependencies (Python stdlib only).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from config import load_config
from notify import notify_all
from verify_loop import check_healthcheck


def check_gh_auth() -> tuple[bool, str]:
    try:
        res = subprocess.run(["gh", "auth", "status"], capture_output=True, text=True, timeout=10)
        if res.returncode == 0:
            return True, "gh CLI authenticated"
        return False, "gh CLI not logged in (run `gh auth login`)"
    except FileNotFoundError:
        return False, "gh CLI not installed (https://cli.github.com)"


def list_gh_secrets() -> set[str] | None:
    try:
        res = subprocess.run(["gh", "secret", "list", "--json", "name"], capture_output=True, text=True, timeout=15)
        if res.returncode != 0:
            return None
        return {item["name"] for item in json.loads(res.stdout)}
    except Exception:  # noqa: BLE001
        return None


def evaluate_setup(
    cfg: dict,
    secret_names: set[str] | None,
    repo_root: Path,
) -> list[dict[str, str]]:
    """Pure preflight checklist evaluator (unit-testable without network/gh)."""
    checks: list[dict[str, str]] = []

    workflows = ["sre-fix.yml", "sre-review.yml", "sre-verify.yml", "sre-notify.yml"]
    missing_wf = [w for w in workflows if not (repo_root / ".github" / "workflows" / w).is_file()]
    checks.append(
        {
            "name": "Workflows installed",
            "status": "ok" if not missing_wf else "warn",
            "detail": "all core workflows present" if not missing_wf else f"not installed (intentional if using --skip): {', '.join(missing_wf)}",
        }
    )

    wf_dir = repo_root / ".github" / "workflows"
    if wf_dir.is_dir():
        overlap_kw = ("incident", "code-review", "claude-review", "sentry", "autofix", "triage")
        overlaps = [
            wf.name
            for wf in sorted(wf_dir.glob("*.y*ml"))
            if not wf.name.startswith("sre-") and any(k in wf.name.lower() for k in overlap_kw)
        ]
        if overlaps:
            checks.append(
                {
                    "name": "Overlapping workflows",
                    "status": "warn",
                    "detail": f"found existing workflows that may double-fire alongside sre-*.yml: {', '.join(overlaps)}",
                }
            )

    provider = str(cfg.get("agent", {}).get("provider") or "claude").lower()
    review_provider = str(cfg.get("agent", {}).get("review_provider") or provider).lower()
    active_providers = {provider, review_provider}

    if "claude" in active_providers:
        checks.append(
            {
                "name": "Claude GitHub App",
                "status": "warn",
                "detail": "confirm https://github.com/apps/claude is installed on this repo (required for Claude Code PRs to trigger sre-review.yml)",
            }
        )

    test_cmd = (cfg.get("repo", {}).get("test_cmd") or "").strip()
    checks.append(
        {
            "name": "Test command configured",
            "status": "ok" if test_cmd and "Configure repo.test_cmd" not in test_cmd else "warn",
            "detail": test_cmd or "not set (Fix Agent won't know how to run tests)",
        }
    )

    if secret_names is None:
        checks.append({"name": "GitHub secrets", "status": "warn", "detail": "could not inspect repo secrets (run inside an authed GitHub repo)"})
    else:
        missing_auth: list[str] = []
        if "claude" in active_providers and not ({"CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY"} & secret_names):
            missing_auth.append("CLAUDE_CODE_OAUTH_TOKEN (or ANTHROPIC_API_KEY)")
        if "antigravity" in active_providers and "GEMINI_API_KEY" not in secret_names:
            missing_auth.append("GEMINI_API_KEY")
        if "codex" in active_providers and "OPENAI_API_KEY" not in secret_names:
            missing_auth.append("OPENAI_API_KEY")
        if "custom" in active_providers and not (cfg.get("agent", {}).get("custom_cmd") or "").strip():
            missing_auth.append("agent.custom_cmd in agentic-sre.json")
        checks.append(
            {
                "name": f"Agent auth ({'/'.join(sorted(active_providers))})",
                "status": "ok" if not missing_auth else "fail",
                "detail": "all configured provider secrets present"
                if not missing_auth
                else f"missing: {', '.join(missing_auth)}",
            }
        )
        has_loop_tok = "SRE_WORKFLOW_TOKEN" in secret_names
        needs_loop = bool(cfg.get("agent", {}).get("auto_revise_on_review_block", True)) or (
            str(cfg.get("source", {}).get("type") or "generic").lower() in {"sentry", "datadog"}
        )
        checks.append(
            {
                "name": "Workflow-chaining PAT (SRE_WORKFLOW_TOKEN)",
                "status": "ok" if has_loop_tok else ("fail" if needs_loop else "warn"),
                "detail": "SRE_WORKFLOW_TOKEN set"
                if has_loop_tok
                else "missing! GitHub's default GITHUB_TOKEN cannot trigger downstream workflows — set a fine-grained PAT (`actions: write`, `issues: write`, `pull_requests: write`) via `gh secret set SRE_WORKFLOW_TOKEN`",
            }
        )
        channels = [c for c in ("SLACK_WEBHOOK_URL", "DISCORD_WEBHOOK_URL", "PAGERDUTY_ROUTING_KEY", "GENERIC_WEBHOOK_URL") if c in secret_names]
        checks.append(
            {
                "name": "Escalation channels",
                "status": "ok" if channels else "warn",
                "detail": f"configured: {', '.join(channels)}" if channels else "GitHub Issues only (set SLACK_WEBHOOK_URL, DISCORD_WEBHOOK_URL, or PAGERDUTY_ROUTING_KEY for alerts)",
            }
        )
        src = (cfg.get("source", {}).get("type") or "generic").lower()
        if src == "sentry":
            has_sentry = "SENTRY_READ_TOKEN" in secret_names
            checks.append(
                {
                    "name": "Sentry read-only token",
                    "status": "ok" if has_sentry else "fail",
                    "detail": "SENTRY_READ_TOKEN set" if has_sentry else "missing SENTRY_READ_TOKEN (required when source.type='sentry')",
                }
            )
        elif src == "datadog":
            has_dd = "DD_API_KEY" in secret_names and "DD_APP_KEY" in secret_names
            checks.append(
                {
                    "name": "Datadog read-only keys",
                    "status": "ok" if has_dd else "fail",
                    "detail": "DD_API_KEY + DD_APP_KEY set" if has_dd else "missing DD_API_KEY or DD_APP_KEY",
                }
            )
    return checks


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify Agentic SRE installation & connectivity.")
    parser.add_argument("--ping", action="store_true", help="Send a test ping to any locally exported webhook env vars")
    parser.add_argument("--root", default=".", help="Repository root directory")
    args = parser.parse_args()

    root = Path(args.root).resolve()
    cfg = load_config(root / "agentic-sre.json")
    gh_ok, gh_detail = check_gh_auth()
    secrets = list_gh_secrets() if gh_ok else None

    results = [{"name": "GitHub CLI", "status": "ok" if gh_ok else "warn", "detail": gh_detail}]
    results.extend(evaluate_setup(cfg, secrets, root))

    hc_url = (cfg.get("deploy", {}).get("healthcheck_url") or "").strip()
    if hc_url:
        ok, msg = check_healthcheck(hc_url, int(cfg.get("deploy", {}).get("healthcheck_expected_status") or 200))
        results.append({"name": f"Healthcheck ({hc_url})", "status": "ok" if ok else "fail", "detail": msg})

    if args.ping:
        sent = notify_all("✅ **Agentic SRE connected** — test notification from `doctor.py`.", username=cfg.get("notify", {}).get("username", "Agentic SRE"))
        results.append({"name": "Test notification ping", "status": "ok" if sent else "warn", "detail": f"sent to: {', '.join(sent)}" if sent else "no local webhook env vars exported"})

    icons = {"ok": "✅", "warn": "⚠️", "fail": "❌"}
    failed = False
    for r in results:
        print(f"{icons.get(r['status'], '•')} {r['name']}: {r['detail']}")
        if r["status"] == "fail":
            failed = True
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
