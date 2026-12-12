"""Preflight health checker (`agentic-sre doctor`) verifying per-role LLM secrets and setup."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from agentic_sre.config import get_role_config, load_config
from agentic_sre.notify import notify_all
from agentic_sre.verify_loop import check_healthcheck


def check_gh_auth() -> tuple[bool, str]:
    try:
        res = subprocess.run(["gh", "auth", "status"], capture_output=True, text=True, timeout=10)
        return (True, "gh CLI authenticated") if res.returncode == 0 else (False, "gh CLI not logged in (`gh auth login`)")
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


def _required_secret_hint(role_cfg: dict) -> tuple[set[str], str]:
    runner = role_cfg["runner"]
    if runner == "claude":
        return {"CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY"}, "CLAUDE_CODE_OAUTH_TOKEN or ANTHROPIC_API_KEY"
    if runner == "antigravity":
        return {"GEMINI_API_KEY"}, "GEMINI_API_KEY"
    if runner == "codex":
        return {"OPENAI_API_KEY"}, "OPENAI_API_KEY"
    if runner in {"openai-compat", "litellm"}:
        key_env = str(role_cfg.get("api_key_env") or "LLM_API_KEY").strip()
        if "localhost" in str(role_cfg.get("base_url") or "") or "127.0.0.1" in str(role_cfg.get("base_url") or ""):
            return set(), "local endpoint (no key required)"
        return {key_env, "LLM_API_KEY"}, f"{key_env} (or LLM_API_KEY)"
    if runner == "custom":
        return set(), "custom CLI runner"
    return set(), runner


def evaluate_setup(cfg: dict, secret_names: set[str] | None, repo_root: Path) -> list[dict[str, str]]:
    checks: list[dict[str, str]] = []

    workflows = ["sre-fix.yml", "sre-review.yml", "sre-verify.yml", "sre-notify.yml"]
    missing_wf = [w for w in workflows if not (repo_root / ".github" / "workflows" / w).is_file()]
    checks.append(
        {
            "name": "Workflows installed",
            "status": "ok" if not missing_wf else "warn",
            "detail": "all core workflows present" if not missing_wf else f"not installed: {', '.join(missing_wf)}",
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
                    "detail": f"existing workflows may double-fire alongside sre-*.yml: {', '.join(overlaps)}",
                }
            )

    role_cfgs = {r: get_role_config(cfg, r) for r in ("fix", "review", "verify")}
    if any(rc["runner"] == "claude" for rc in role_cfgs.values()):
        checks.append(
            {
                "name": "Claude GitHub App",
                "status": "warn",
                "detail": "confirm https://github.com/apps/claude is installed (needed for Claude Code PRs to trigger sre-review.yml)",
            }
        )

    test_cmd = (cfg.get("repo", {}).get("test_cmd") or "").strip()
    checks.append(
        {
            "name": "Test command configured",
            "status": "ok" if test_cmd else "warn",
            "detail": test_cmd or "not set in agentic-sre.json",
        }
    )

    if secret_names is None:
        checks.append({"name": "GitHub secrets", "status": "warn", "detail": "run inside an authed GitHub repo to verify secrets"})
    else:
        for role, rc in role_cfgs.items():
            accepted, hint = _required_secret_hint(rc)
            ok = (not accepted) or bool(accepted & secret_names)
            checks.append(
                {
                    "name": f"Agent auth [{role}: {rc['runner']}]",
                    "status": "ok" if ok else "fail",
                    "detail": f"ready ({rc.get('model') or 'default'})" if ok else f"missing secret: {hint}",
                }
            )

        has_loop_tok = "SRE_WORKFLOW_TOKEN" in secret_names
        needs_loop = bool(cfg.get("policy", {}).get("auto_revise_on_review_block", True)) or (
            str(cfg.get("source", {}).get("type") or "generic").lower() in {"sentry", "datadog"}
        )
        checks.append(
            {
                "name": "Workflow-chaining PAT (SRE_WORKFLOW_TOKEN)",
                "status": "ok" if has_loop_tok else ("fail" if needs_loop else "warn"),
                "detail": "SRE_WORKFLOW_TOKEN set"
                if has_loop_tok
                else "missing! Set fine-grained PAT (`actions: write`, `issues: write`, `pull_requests: write`) via `gh secret set SRE_WORKFLOW_TOKEN`",
            }
        )

        channels = [c for c in ("SLACK_WEBHOOK_URL", "DISCORD_WEBHOOK_URL", "PAGERDUTY_ROUTING_KEY", "GENERIC_WEBHOOK_URL") if c in secret_names]
        checks.append(
            {
                "name": "Escalation channels",
                "status": "ok" if channels else "warn",
                "detail": f"configured: {', '.join(channels)}" if channels else "GitHub Issues only",
            }
        )

        src = (cfg.get("source", {}).get("type") or "generic").lower()
        if src == "sentry":
            checks.append(
                {
                    "name": "Sentry read-only token",
                    "status": "ok" if "SENTRY_READ_TOKEN" in secret_names else "fail",
                    "detail": "SENTRY_READ_TOKEN set" if "SENTRY_READ_TOKEN" in secret_names else "missing SENTRY_READ_TOKEN",
                }
            )
        elif src == "datadog":
            ok_dd = {"DD_API_KEY", "DD_APP_KEY"} <= secret_names
            checks.append(
                {
                    "name": "Datadog read-only keys",
                    "status": "ok" if ok_dd else "fail",
                    "detail": "DD_API_KEY + DD_APP_KEY set" if ok_dd else "missing DD_API_KEY or DD_APP_KEY",
                }
            )
    return checks


def run_doctor(root: Path, *, ping: bool = False) -> int:
    cfg = load_config(root / "agentic-sre.json")
    gh_ok, gh_detail = check_gh_auth()
    secrets = list_gh_secrets() if gh_ok else None

    results = [{"name": "GitHub CLI", "status": "ok" if gh_ok else "warn", "detail": gh_detail}]
    results.extend(evaluate_setup(cfg, secrets, root))

    hc_url = (cfg.get("deploy", {}).get("healthcheck_url") or "").strip()
    if hc_url:
        ok, msg = check_healthcheck(hc_url, int(cfg.get("deploy", {}).get("healthcheck_expected_status") or 200))
        results.append({"name": f"Boot healthcheck ({hc_url})", "status": "ok" if ok else "fail", "detail": msg})

    if ping:
        sent = notify_all("✅ **Agentic SRE connected** — test notification.", username=cfg.get("notify", {}).get("username", "Agentic SRE"))
        results.append({"name": "Test ping", "status": "ok" if sent else "warn", "detail": f"sent to: {', '.join(sent)}" if sent else "no local webhook env vars exported"})

    icons = {"ok": "✅", "warn": "⚠️", "fail": "❌"}
    failed = False
    for r in results:
        print(f"{icons.get(r['status'], '•')} {r['name']}: {r['detail']}")
        if r["status"] == "fail":
            failed = True
    return 1 if failed else 0
