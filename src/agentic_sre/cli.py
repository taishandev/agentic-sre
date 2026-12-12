"""Unified CLI entrypoint for `agentic-sre`."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from agentic_sre import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentic-sre", description="100% GitHub-native, LLM-agnostic autonomous SRE CLI.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_setup = sub.add_parser("setup", help="Interactive setup wizard to install Agentic SRE in this repo")
    p_setup.add_argument("--target", default=".", help="Target repository directory")
    p_setup.add_argument("--yes", action="store_true", help="Non-interactive install with detected defaults")
    p_setup.add_argument("--skip", default="", help="Comma-separated modules to skip (fix,review,verify,poll,notify)")

    p_doc = sub.add_parser("doctor", help="Verify workflows, per-role LLM secrets, and healthcheck")
    p_doc.add_argument("--root", default=".", help="Repository root")
    p_doc.add_argument("--ping", action="store_true", help="Send a test ping to locally exported webhook URLs")

    p_run = sub.add_parser("run", help="Run an SRE role (`fix`, `review`, or `verify`) using the configured LLM/runner")
    p_run.add_argument("role", choices=["fix", "review", "verify"])
    p_run.add_argument("--prompt-file", default="", help="Path to prompt file (defaults to stdin if omitted)")
    p_run.add_argument("--verdict-file", default="", help="Output path for review JSON verdict")

    sub.add_parser("poll", help="Poll configured alert source (Sentry/Datadog) and open incident issues")

    p_dep = sub.add_parser("deploy-check", help="Wait for live deploy and match merged incident fix PRs")
    p_dep.add_argument("--sha", default="", help="Deployed commit SHA (or DEPLOYED_SHA env var)")

    p_ver = sub.add_parser("verify-loop", help="Run 4-layer honest $0-LLM post-deploy verification")
    p_ver.add_argument("--issue", default="", help="Incident issue number (or INCIDENT_ISSUE env var)")
    p_ver.add_argument("--sha", default="", help="Deployed commit SHA (or DEPLOYED_SHA env var)")

    sub.add_parser("fetch-logs", help="Print recent git log + optional Render/Vercel/custom runtime logs")
    sub.add_parser("notify", help="Mirror current GitHub Actions incident event to Slack/Discord/PagerDuty")

    p_guard = sub.add_parser("guardrails", help="Run deterministic CI guardrails (check-closing, check-paths, check-verdict, extract-incident)")
    p_guard.add_argument("guard_args", nargs=argparse.REMAINDER)

    p_rcfg = sub.add_parser("role-config", help="Print resolved role + repo config in GITHUB_OUTPUT key=value format")
    p_rcfg.add_argument("role", choices=["fix", "review", "verify"])

    p_mcp = sub.add_parser("write-mcp-config", help="Write optional read-only MCP config JSON (Sentry + custom mcp_servers)")
    p_mcp.add_argument("output", help="Destination JSON file path")

    args = parser.parse_args(argv)

    if args.cmd == "setup":
        from agentic_sre.setup_wizard import run_interactive_setup

        return run_interactive_setup(Path(args.target), yes=args.yes, skip_csv=args.skip)

    if args.cmd == "doctor":
        from agentic_sre.doctor import run_doctor

        return run_doctor(Path(args.root), ping=args.ping)

    if args.cmd == "run":
        from agentic_sre.runner import run_role

        prompt = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file else sys.stdin.read()
        verdict = Path(args.verdict_file) if args.verdict_file else None
        return run_role(args.role, prompt=prompt, verdict_file=verdict)

    if args.cmd == "poll":
        from agentic_sre.poll_incidents import run_poll

        return run_poll()

    if args.cmd == "deploy-check":
        from agentic_sre.deploy_check import run_deploy_check

        sha = (args.sha or os.environ.get("DEPLOYED_SHA") or "").strip()
        if not sha:
            print("Missing --sha or DEPLOYED_SHA", file=sys.stderr)
            return 2
        return run_deploy_check(sha)

    if args.cmd == "verify-loop":
        from agentic_sre.verify_loop import run_verify_loop

        issue = (args.issue or os.environ.get("INCIDENT_ISSUE") or "").strip()
        sha = (args.sha or os.environ.get("DEPLOYED_SHA") or "").strip()
        if not issue or not sha:
            print("Missing --issue/--sha (or INCIDENT_ISSUE/DEPLOYED_SHA)", file=sys.stderr)
            return 2
        return run_verify_loop(issue, sha)

    if args.cmd == "fetch-logs":
        from agentic_sre.fetch_logs import collect_deploy_context

        print(collect_deploy_context())
        return 0

    if args.cmd == "notify":
        from agentic_sre.notify import run_from_github_env

        return run_from_github_env()

    if args.cmd == "guardrails":
        from agentic_sre.guardrails import cli_main

        return cli_main(args.guard_args)

    if args.cmd == "role-config":
        from agentic_sre.config import get_role_config, load_config

        cfg = load_config()
        rc = get_role_config(cfg, args.role)
        repo = cfg.get("repo") or {}
        policy = cfg.get("policy") or {}
        deploy = cfg.get("deploy") or {}
        src = cfg.get("source") or {}
        kv = {
            "runner": rc["runner"],
            "model": str(rc.get("model") or ""),
            "max_turns": str(rc.get("max_turns") or 45),
            "setup_cmd": str(repo.get("setup_cmd") or ""),
            "lint_cmd": str(repo.get("lint_cmd") or ""),
            "test_cmd": str(repo.get("test_cmd") or ""),
            "owner": str(repo.get("owner") or ""),
            "protected": ",".join(repo.get("protected_paths") or [".github/", "agentic-sre.json"]),
            "alert_prefixes": ",".join(src.get("alert_prefixes") or []),
            "max_attempts": str(policy.get("max_fix_attempts") or 2),
            "auto_revise": "true" if policy.get("auto_revise_on_review_block", True) else "false",
            "auto_merge": "true" if policy.get("auto_merge", False) else "false",
            "deploy_trigger": str(deploy.get("trigger") or "deployment_status"),
            "deploy_environment": str(deploy.get("environment") or "production"),
        }
        for k, v in kv.items():
            clean_v = v.replace("\r", " ").replace("\n", " ")
            print(f"{k}={clean_v}")
        return 0

    if args.cmd == "write-mcp-config":
        import json

        from agentic_sre.config import load_config

        cfg = load_config()
        servers = dict(cfg.get("mcp_servers") or {})
        sentry_tok = (os.environ.get("SENTRY_READ_TOKEN") or "").strip()
        if sentry_tok and "sentry" not in servers:
            servers["sentry"] = {
                "command": "npx",
                "args": ["-y", "@sentry/mcp-server@latest"],
                "env": {"SENTRY_ACCESS_TOKEN": sentry_tok},
            }
        out_path = Path(args.output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps({"mcpServers": servers}, indent=2) + "\n", encoding="utf-8")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
