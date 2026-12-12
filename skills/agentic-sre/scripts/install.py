#!/usr/bin/env python3
"""Zero-dependency installer for Agentic SRE.

Installs `.github/workflows/sre-*.yml`, `.github/agentic-sre/`, `agentic-sre.json`,
and starter `REVIEW.md` into any target repository, auto-detecting stack commands,
alert SDKs, hosting provider, and sensitive protected paths.

Works both:
- Locally from a cloned repo / installed Agent Skill directory, OR
- Standalone via curl (`curl -sSL .../install.py | python3 - --target .`),
  automatically fetching template files from GitHub when local templates aren't adjacent.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any

RAW_BASE = "https://raw.githubusercontent.com/taishandev/agentic-sre/main"

TEMPLATE_FILES = [
    ".github/workflows/sre-fix.yml",
    ".github/workflows/sre-review.yml",
    ".github/workflows/sre-verify.yml",
    ".github/workflows/sre-poll.yml",
    ".github/workflows/sre-notify.yml",
    ".github/agentic-sre/prompts/fix.md",
    ".github/agentic-sre/prompts/review.md",
    ".github/agentic-sre/prompts/verify.md",
    ".github/agentic-sre/scripts/config.py",
    ".github/agentic-sre/scripts/deploy_check.py",
    ".github/agentic-sre/scripts/doctor.py",
    ".github/agentic-sre/scripts/fetch_logs.py",
    ".github/agentic-sre/scripts/guardrails.py",
    ".github/agentic-sre/scripts/notify.py",
    ".github/agentic-sre/scripts/poll_incidents.py",
    ".github/agentic-sre/scripts/sources.py",
    ".github/agentic-sre/scripts/verify_loop.py",
    ".github/agentic-sre/REVIEW.template.md",
]


def detect_stack(target: Path) -> dict[str, str]:
    """Auto-detect setup, lint, and test commands from common project manifests."""
    pkg = target / "package.json"
    if pkg.is_file():
        data = json.loads(pkg.read_text(encoding="utf-8"))
        scripts = data.get("scripts") or {}
        if (target / "pnpm-lock.yaml").is_file():
            pm, setup = "pnpm", "pnpm install --frozen-lockfile"
        elif (target / "bun.lock").is_file() or (target / "bun.lockb").is_file():
            pm, setup = "bun", "bun install --frozen-lockfile"
        elif (target / "yarn.lock").is_file():
            pm, setup = "yarn", "yarn install --frozen-lockfile"
        else:
            pm, setup = "npm", "npm ci"
        return {
            "stack": "node",
            "setup_cmd": setup,
            "lint_cmd": f"{pm} run lint" if "lint" in scripts else "",
            "test_cmd": f"{pm} test" if "test" in scripts else "",
        }

    if (target / "pyproject.toml").is_file() or (target / "requirements.txt").is_file():
        if (target / "uv.lock").is_file():
            setup = "uv sync"
            test_cmd = "uv run pytest"
            lint_cmd = "uv run ruff check ."
        elif (target / "requirements.txt").is_file():
            req_dev = " -r requirements-dev.txt" if (target / "requirements-dev.txt").is_file() else ""
            setup = f"python3 -m venv .venv && .venv/bin/pip install -r requirements.txt{req_dev}"
            test_cmd = ".venv/bin/pytest"
            lint_cmd = ".venv/bin/ruff check ."
        else:
            setup = "pip install -e .[dev]"
            test_cmd = "pytest"
            lint_cmd = ""
        return {"stack": "python", "setup_cmd": setup, "lint_cmd": lint_cmd, "test_cmd": test_cmd}

    if (target / "go.mod").is_file():
        return {"stack": "go", "setup_cmd": "go mod download", "lint_cmd": "go vet ./...", "test_cmd": "go test ./..."}

    if (target / "Cargo.toml").is_file():
        return {
            "stack": "rust",
            "setup_cmd": "cargo fetch",
            "lint_cmd": "cargo clippy --all-targets",
            "test_cmd": "cargo test",
        }

    return {"stack": "generic", "setup_cmd": "", "lint_cmd": "", "test_cmd": ""}


def detect_source(target: Path) -> str:
    """Detect whether Sentry or Datadog SDKs appear in project manifests."""
    corpus = ""
    for fname in ("package.json", "pyproject.toml", "requirements.txt", "go.mod", "Cargo.toml"):
        f = target / fname
        if f.is_file():
            corpus += f.read_text(encoding="utf-8", errors="ignore").lower() + "\n"
    if "sentry" in corpus:
        return "sentry"
    if "dd-trace" in corpus or "ddtrace" in corpus or "datadog" in corpus:
        return "datadog"
    return "generic"


def detect_deploy_trigger(target: Path) -> str:
    """Pick native `deployment_status` (Vercel/Railway/Fly/CF/GH) or `push` (Render/generic)."""
    if any((target / f).is_file() for f in ("vercel.json", "fly.toml", "railway.toml", "wrangler.jsonc", "wrangler.toml")):
        return "deployment_status"
    if (target / "render.yaml").is_file():
        return "push"
    return "deployment_status"


def detect_protected_paths(target: Path) -> list[str]:
    """Always lock workflow/config paths plus common sensitive directories if present."""
    protected = [".github/", "agentic-sre.json"]
    candidates = [
        "auth",
        "billing",
        "payments",
        "migrations",
        "alembic",
        "prisma/migrations",
        "src/auth",
        "src/billing",
        "app/auth",
        "app/billing",
    ]
    for rel in candidates:
        if (target / rel).exists():
            protected.append(rel + "/")
    return protected


def detect_default_branch(target: Path) -> str:
    try:
        out = subprocess.run(
            ["git", "-C", str(target), "symbolic-ref", "--short", "refs/remotes/origin/HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        if "/" in out:
            return out.split("/", 1)[1]
    except Exception:  # noqa: BLE001
        pass
    return "main"


def find_local_repo_root() -> Path | None:
    """Walk up from this script to find the agentic-sre template repo if installed locally."""
    here = Path(__file__).resolve()
    for parent in (here.parent, *here.parents):
        if (parent / ".github" / "workflows" / "sre-fix.yml").is_file():
            return parent
    return None


def copy_template_file(rel: str, dst_root: Path, src_root: Path | None, ref: str) -> None:
    dst = dst_root / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if src_root is not None and (src_root / rel).is_file():
        shutil.copy2(src_root / rel, dst)
        return
    url = f"{RAW_BASE.replace('/main', '/' + ref)}/{rel}"
    req = urllib.request.Request(url, headers={"User-Agent": "agentic-sre-installer"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        dst.write_bytes(resp.read())


WORKFLOW_MODULES = {
    "fix": ".github/workflows/sre-fix.yml",
    "review": ".github/workflows/sre-review.yml",
    "verify": ".github/workflows/sre-verify.yml",
    "poll": ".github/workflows/sre-poll.yml",
    "notify": ".github/workflows/sre-notify.yml",
}


def detect_existing_workflows(target: Path) -> list[str]:
    """Detect existing review/incident/SRE workflows that could double-fire alongside agentic-sre."""
    wf_dir = target / ".github" / "workflows"
    if not wf_dir.is_dir():
        return []
    conflicts: list[str] = []
    keywords = ("incident", "code-review", "claude-review", "sentry", "autofix", "triage", "sre")
    for wf in sorted(wf_dir.glob("*.y*ml")):
        if wf.name.startswith("sre-"):
            continue
        lower = wf.name.lower()
        if any(k in lower for k in keywords):
            conflicts.append(wf.name)
    return conflicts


def install(
    target: Path,
    *,
    owner: str = "",
    provider: str = "claude",
    review_provider: str = "",
    source: str = "",
    trigger: str = "",
    healthcheck_url: str = "",
    skip: set[str] | None = None,
    ref: str = "main",
    src_root: Path | None = None,
) -> dict[str, Any]:
    target = target.resolve()
    skip_set = {s.strip().lower() for s in (skip or set()) if s.strip()}
    detected = detect_stack(target)
    resolved_source = source or detect_source(target)
    resolved_trigger = trigger or detect_deploy_trigger(target)
    protected = detect_protected_paths(target)
    default_branch = detect_default_branch(target)
    existing_conflicts = detect_existing_workflows(target)
    local_root = src_root if src_root is not None else find_local_repo_root()

    skipped_files = {WORKFLOW_MODULES[m] for m in skip_set if m in WORKFLOW_MODULES}
    for rel in TEMPLATE_FILES:
        if rel in skipped_files:
            continue
        copy_template_file(rel, target, local_root, ref)

    cfg: dict[str, Any] = {
        "agent": {
            "provider": provider or "claude",
            "review_provider": review_provider,
            "model": "",
            "custom_cmd": "",
            "max_fix_attempts": 2,
            "max_incidents_per_hour": 3,
            "fix_max_turns": 60,
            "review_max_turns": 45,
            "auto_merge": False,
            "auto_revise_on_review_block": True,
        },
        "repo": {
            "default_branch": default_branch,
            "owner": owner.strip().lstrip("@"),
            "setup_cmd": detected["setup_cmd"],
            "lint_cmd": detected["lint_cmd"],
            "test_cmd": detected["test_cmd"],
            "protected_paths": protected,
        },
        "source": {
            "type": resolved_source,
            "sentry": {
                "org": "",
                "project": "",
                "environment": "production",
                "min_events": 1,
                "query": "is:unresolved level:error",
            },
            "datadog": {
                "site": "datadoghq.com",
                "monitor_tags": ["env:production"],
            },
        },
        "deploy": {
            "trigger": resolved_trigger,
            "environment": "production",
            "smoke_cmd": "",
            "log_cmd": "",
            "healthcheck_url": healthcheck_url.strip(),
            "healthcheck_expected_status": 200,
            "verify_window_minutes": 15,
            "verify_poll_seconds": 120,
            "auto_close_after_verify": True,
        },
        "notify": {
            "username": "Agentic SRE",
            "escalate_on_block": True,
        },
        "mcp_servers": {},
    }

    cfg_path = target / "agentic-sre.json"
    if not cfg_path.exists():
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

    review_path = target / "REVIEW.md"
    tmpl_path = target / ".github" / "agentic-sre" / "REVIEW.template.md"
    if not review_path.exists() and tmpl_path.is_file():
        shutil.copy2(tmpl_path, review_path)

    return {
        "target": str(target),
        "stack": detected["stack"],
        "source": resolved_source,
        "deploy_trigger": resolved_trigger,
        "protected_paths": protected,
        "skipped_modules": sorted(skip_set),
        "existing_overlapping_workflows": existing_conflicts,
        "config_created": str(cfg_path),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Install Agentic SRE into a repository.")
    parser.add_argument("--target", default=".", help="Target repository directory (default: .)")
    parser.add_argument("--owner", default="", help="GitHub login to mention on escalations")
    parser.add_argument("--provider", default="claude", choices=["claude", "antigravity", "codex", "custom"], help="Agent provider in CI")
    parser.add_argument("--review-provider", default="", choices=["", "claude", "antigravity", "codex", "custom"], help="Optional separate provider for fresh review")
    parser.add_argument("--source", default="", choices=["", "generic", "sentry", "datadog"], help="Alert source type")
    parser.add_argument("--trigger", default="", choices=["", "deployment_status", "push"], help="Deploy verify trigger")
    parser.add_argument("--healthcheck-url", default="", help="Optional production boot healthcheck URL")
    parser.add_argument("--skip", default="", help="Comma-separated modules to skip (fix,review,verify,poll,notify)")
    parser.add_argument("--ref", default="main", help="Git ref when fetching remote templates")
    args = parser.parse_args()

    summary = install(
        Path(args.target),
        owner=args.owner,
        provider=args.provider,
        review_provider=args.review_provider,
        source=args.source,
        trigger=args.trigger,
        healthcheck_url=args.healthcheck_url,
        skip=set(args.skip.split(",")) if args.skip else set(),
        ref=args.ref,
    )
    print(json.dumps(summary, indent=2))
    if summary["existing_overlapping_workflows"]:
        print("\n⚠️  Existing overlapping workflows detected:", ", ".join(summary["existing_overlapping_workflows"]))
        print("   Avoid double-triggering: migrate/remove them on a PR branch or re-run with --skip.")
    print("\nNext steps (set GitHub repo secrets for your chosen provider):")
    if args.provider == "claude" or args.review_provider == "claude":
        print("  - Install Claude GitHub App: https://github.com/apps/claude")
        print("  - gh secret set CLAUDE_CODE_OAUTH_TOKEN   # from `claude setup-token` (or ANTHROPIC_API_KEY)")
    if args.provider == "antigravity" or args.review_provider == "antigravity":
        print("  - gh secret set GEMINI_API_KEY            # Google AI Studio key for headless `agy` CLI")
    if args.provider == "codex" or args.review_provider == "codex":
        print("  - gh secret set OPENAI_API_KEY            # for `openai/codex-action@v1`")
    if args.provider == "custom" or args.review_provider == "custom":
        print("  - Set `agent.custom_cmd` in agentic-sre.json + gh secret set OPENROUTER_API_KEY (or CUSTOM_API_KEY)")
    print("  - gh secret set SRE_WORKFLOW_TOKEN        # fine-grained PAT (actions/issues/pull_requests: write) — required for polling & auto-loops")
    print("  - gh secret set SLACK_WEBHOOK_URL         # or DISCORD_WEBHOOK_URL / PAGERDUTY_ROUTING_KEY")
    if summary["source"] == "sentry":
        print("  - gh secret set SENTRY_READ_TOKEN         # read-only Sentry token")


if __name__ == "__main__":
    main()
