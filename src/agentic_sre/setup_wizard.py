"""Interactive `agentic-sre setup` wizard + non-interactive `--yes` installer.

Fixes multi-language detection (scans root + 1-level subdirs like `rust/Cargo.toml`
or `backend/pyproject.toml`), detects overlapping workflows so existing SRE setups
are never double-fired, lets each role (`fix`, `review`, `verify`) pick ANY
runner/LLM, and bundles all templates inside the package (works offline!).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from importlib import resources
from pathlib import Path
from typing import Any

from agentic_sre.config import PRESET_ENDPOINTS

WORKFLOW_MODULES = {
    "fix": "sre-fix.yml",
    "review": "sre-review.yml",
    "verify": "sre-verify.yml",
    "poll": "sre-poll.yml",
    "notify": "sre-notify.yml",
}


def detect_stacks(target: Path) -> list[dict[str, str]]:
    """Detect ALL stacks in repo root and 1-level subdirs (handles polyglot repos like Python+Rust)."""
    found: list[dict[str, str]] = []
    search_dirs = [target] + [p for p in sorted(target.iterdir()) if p.is_dir() and not p.name.startswith(".")]

    for d in search_dirs:
        rel = "" if d == target else d.name
        if (d / "Cargo.toml").is_file():
            manifest = f" --manifest-path {rel}/Cargo.toml" if rel else ""
            found.append(
                {
                    "stack": f"rust ({rel or 'root'})",
                    "setup_cmd": f"cargo fetch{manifest}",
                    "lint_cmd": f"cargo clippy{manifest} --all-targets",
                    "test_cmd": f"cargo test{manifest}",
                }
            )
        if (d / "package.json").is_file():
            data = json.loads((d / "package.json").read_text(encoding="utf-8"))
            scripts = data.get("scripts") or {}
            if (d / "pnpm-lock.yaml").is_file():
                pm = f"pnpm --dir {rel}" if rel else "pnpm"
                setup = f"{pm} install --frozen-lockfile"
            elif (d / "bun.lock").is_file() or (d / "bun.lockb").is_file():
                pm = f"bun --cwd {rel}" if rel else "bun"
                setup = f"{pm} install --frozen-lockfile"
            elif (d / "yarn.lock").is_file():
                pm = f"yarn --cwd {rel}" if rel else "yarn"
                setup = f"{pm} install --frozen-lockfile"
            else:
                pm = f"npm --prefix {rel}" if rel else "npm"
                setup = f"{pm} ci"
            found.append(
                {
                    "stack": f"node ({rel or 'root'})",
                    "setup_cmd": setup,
                    "lint_cmd": f"{pm} run lint" if "lint" in scripts else "",
                    "test_cmd": f"{pm} test" if "test" in scripts else "",
                }
            )
        if (d / "pyproject.toml").is_file() or (d / "requirements.txt").is_file():
            if (d / "uv.lock").is_file():
                uv_base = f"uv --directory {rel}" if rel else "uv"
                setup, lint_cmd, test_cmd = f"{uv_base} sync", f"{uv_base} run ruff check .", f"{uv_base} run pytest"
            elif (d / "requirements.txt").is_file():
                req = f"{rel}/requirements.txt" if rel else "requirements.txt"
                req_dev = f" -r {rel}/requirements-dev.txt" if (d / "requirements-dev.txt").is_file() else ""
                setup = f"python3 -m venv .venv && .venv/bin/pip install -r {req}{req_dev}"
                lint_cmd = f".venv/bin/ruff check {rel or '.'}"
                test_cmd = f".venv/bin/pytest {rel}".strip()
            else:
                setup = f"pip install -e '{rel or '.'}[dev]'"
                lint_cmd = ""
                test_cmd = f"pytest {rel}".strip()
            found.append(
                {
                    "stack": f"python ({rel or 'root'})",
                    "setup_cmd": setup,
                    "lint_cmd": lint_cmd,
                    "test_cmd": test_cmd,
                }
            )
        if (d / "go.mod").is_file():
            go_base = f"go -C {rel}" if rel else "go"
            found.append(
                {
                    "stack": f"go ({rel or 'root'})",
                    "setup_cmd": f"{go_base} mod download",
                    "lint_cmd": f"{go_base} vet ./...",
                    "test_cmd": f"{go_base} test ./...",
                }
            )
    return found


def detect_source(target: Path) -> str:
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
    if any((target / f).is_file() for f in ("vercel.json", "fly.toml", "railway.toml", "wrangler.jsonc", "wrangler.toml")):
        return "deployment_status"
    if (target / "render.yaml").is_file():
        return "push"
    return "deployment_status"


def detect_protected_paths(target: Path) -> list[str]:
    protected = [".github/", "agentic-sre.json"]
    for rel in ("auth", "billing", "payments", "migrations", "alembic", "prisma/migrations", "src/auth", "src/billing", "app/auth", "app/billing"):
        if (target / rel).exists():
            protected.append(rel + "/")
    return protected


def detect_existing_workflows(target: Path) -> list[str]:
    wf_dir = target / ".github" / "workflows"
    if not wf_dir.is_dir():
        return []
    keywords = ("incident", "code-review", "claude-review", "sentry", "autofix", "triage", "sre")
    return [
        wf.name
        for wf in sorted(wf_dir.glob("*.y*ml"))
        if not wf.name.startswith("sre-") and any(k in wf.name.lower() for k in keywords)
    ]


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


def _copy_bundled_templates(target: Path, skip_set: set[str]) -> None:
    tmpl_root = resources.files("agentic_sre") / "templates"

    wf_dst = target / ".github" / "workflows"
    wf_dst.mkdir(parents=True, exist_ok=True)
    for mod, fname in WORKFLOW_MODULES.items():
        if mod in skip_set:
            continue
        content = (tmpl_root / "workflows" / fname).read_text(encoding="utf-8")
        (wf_dst / fname).write_text(content, encoding="utf-8")

    prompts_dst = target / ".github" / "agentic-sre" / "prompts"
    prompts_dst.mkdir(parents=True, exist_ok=True)
    for pname in ("fix.md", "review.md", "verify.md"):
        content = (tmpl_root / "prompts" / pname).read_text(encoding="utf-8")
        (prompts_dst / pname).write_text(content, encoding="utf-8")

    review_md = target / "REVIEW.md"
    if not review_md.exists():
        review_md.write_text((tmpl_root / "REVIEW.template.md").read_text(encoding="utf-8"), encoding="utf-8")


def _ask(prompt: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    try:
        val = input(f"{prompt}{suffix}: ").strip()
    except EOFError:
        return default
    return val or default


def _pick_role_agent(role_label: str, default_runner: str = "claude") -> dict[str, Any]:
    print(f"\nPick runner for {role_label}:")
    print("  1) Claude Code (Claude subscription via `claude setup-token` or ANTHROPIC_API_KEY)")
    print("  2) Google Antigravity CLI (`agy` + GEMINI_API_KEY)")
    print("  3) OpenAI Codex (`codex` + OPENAI_API_KEY)")
    print("  4) DeepSeek API (`deepseek-reasoner` / `deepseek-chat`)")
    print("  5) OpenRouter (any model: Kimi, Qwen, Claude, GPT, Llama, etc.)")
    print("  6) Local / Self-hosted OpenAI-compatible (Ollama, vLLM, Modal, custom URL)")
    print("  7) LiteLLM (100+ providers: Bedrock, Vertex, Azure, Anthropic, etc.)")
    print("  8) Custom CLI command (`opencode`, `aider`, etc.)")
    choice = _ask("Choice (1-8)", "1")
    if choice == "2":
        model = _ask("Antigravity model slug (blank for default, e.g. gemini-4-neon-high)", "")
        return {"runner": "antigravity", **({"model": model} if model else {})}
    if choice == "3":
        model = _ask("Codex model (blank for default)", "")
        return {"runner": "codex", **({"model": model} if model else {})}
    if choice == "4":
        model = _ask("DeepSeek model", "deepseek-reasoner")
        return {"runner": "deepseek", "model": model}
    if choice == "5":
        model = _ask("OpenRouter model slug", "anthropic/claude-sonnet-4")
        return {"runner": "openrouter", "model": model}
    if choice == "6":
        base_url = _ask("OpenAI-compatible base URL", PRESET_ENDPOINTS["ollama"]["base_url"])
        model = _ask("Model name", "qwen3-coder")
        key_env = _ask("API key env var name (blank if none)", "LLM_API_KEY")
        return {"runner": "openai-compat", "base_url": base_url, "model": model, "api_key_env": key_env}
    if choice == "7":
        model = _ask("LiteLLM model string (e.g. bedrock/anthropic.claude-..., deepseek/deepseek-reasoner)", "deepseek/deepseek-reasoner")
        key_env = _ask("API key env var name", "LLM_API_KEY")
        return {"runner": "litellm", "model": model, "api_key_env": key_env}
    if choice == "8":
        cmd = _ask("Custom CLI command (receives $SRE_PROMPT_FILE)", 'opencode run "$(cat "$SRE_PROMPT_FILE")"')
        return {"runner": "custom", "custom_cmd": cmd}
    return {"runner": default_runner}


def install_to_repo(
    target: Path,
    *,
    owner: str = "",
    agents_cfg: dict[str, Any] | None = None,
    source: str = "",
    trigger: str = "",
    setup_cmd: str = "",
    lint_cmd: str = "",
    test_cmd: str = "",
    healthcheck_url: str = "",
    skip: set[str] | None = None,
    overwrite_config: bool = False,
) -> dict[str, Any]:
    target = target.resolve()
    skip_set = {s.strip().lower() for s in (skip or set()) if s.strip()}
    stacks = detect_stacks(target)
    primary = stacks[0] if stacks else {"stack": "generic", "setup_cmd": "", "lint_cmd": "", "test_cmd": ""}
    resolved_source = source or detect_source(target)
    resolved_trigger = trigger or detect_deploy_trigger(target)
    protected = detect_protected_paths(target)
    default_branch = detect_default_branch(target)
    conflicts = detect_existing_workflows(target)

    _copy_bundled_templates(target, skip_set)

    cfg: dict[str, Any] = {
        "agents": agents_cfg
        or {
            "default": {"runner": "claude", "model": "", "base_url": "", "api_key_env": "", "custom_cmd": "", "max_turns": 50},
            "fix": {},
            "review": {},
            "verify": {"max_turns": 20},
        },
        "policy": {
            "max_fix_attempts": 2,
            "max_incidents_per_hour": 3,
            "auto_merge": False,
            "auto_revise_on_review_block": True,
        },
        "repo": {
            "default_branch": default_branch,
            "owner": owner.strip().lstrip("@"),
            "setup_cmd": setup_cmd or primary["setup_cmd"],
            "lint_cmd": lint_cmd or primary["lint_cmd"],
            "test_cmd": test_cmd or primary["test_cmd"],
            "protected_paths": protected,
        },
        "source": {
            "type": resolved_source,
            "alert_prefixes": [],
            "sentry": {"org": "", "project": "", "environment": "production", "min_events": 1, "query": "is:unresolved level:error"},
            "datadog": {"site": "datadoghq.com", "monitor_tags": ["env:production"]},
        },
        "deploy": {
            "trigger": resolved_trigger,
            "environment": "production",
            "smoke_cmd": "",
            "log_cmd": "",
            "ready_cmd": "",
            "healthcheck_url": healthcheck_url.strip(),
            "healthcheck_expected_status": 200,
            "verify_window_minutes": 15,
            "verify_poll_seconds": 120,
            "auto_close_after_verify": True,
        },
        "notify": {"username": "Agentic SRE", "escalate_on_block": True},
        "mcp_servers": {},
    }

    cfg_path = target / "agentic-sre.json"
    if overwrite_config or not cfg_path.exists():
        cfg_path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")

    return {
        "target": str(target),
        "detected_stacks": [s["stack"] for s in stacks] or ["generic"],
        "source": resolved_source,
        "deploy_trigger": resolved_trigger,
        "protected_paths": protected,
        "skipped_modules": sorted(skip_set),
        "existing_overlapping_workflows": conflicts,
        "config_path": str(cfg_path),
    }


def run_interactive_setup(target: Path, *, yes: bool = False, skip_csv: str = "") -> int:
    target = target.resolve()
    stacks = detect_stacks(target)
    conflicts = detect_existing_workflows(target)
    source = detect_source(target)
    trigger = detect_deploy_trigger(target)
    skip_set = {s.strip().lower() for s in skip_csv.split(",") if s.strip()}

    print("\n=== Agentic SRE Setup ===")
    print(f"Repo:            {target}")
    print(f"Detected stacks: {', '.join(s['stack'] for s in stacks) or 'none detected'}")
    print(f"Alert SDK found: {source}")
    print(f"Deploy trigger:  {trigger}")
    if conflicts:
        print(f"⚠️  Existing overlapping workflows: {', '.join(conflicts)}")

    if yes:
        summary = install_to_repo(target, skip=skip_set)
        print(json.dumps(summary, indent=2))
        return 0

    if conflicts:
        print("\nExisting SRE/review workflows detected! Don't double-fire:")
        print("  1) Install modularly (skip overlapping modules via --skip)")
        print("  2) Install all sre-*.yml anyway (remember to remove old workflows on a PR branch)")
        print("  3) Abort setup")
        c = _ask("Choice (1-3)", "1")
        if c == "3":
            print("Aborted — no files changed.")
            return 0
        if c == "1":
            extra_skip = _ask("Modules to skip (comma-separated: fix,review,verify,poll,notify)", "review")
            skip_set.update(s.strip().lower() for s in extra_skip.split(",") if s.strip())

    primary = stacks[0] if stacks else {"setup_cmd": "", "lint_cmd": "", "test_cmd": ""}
    if len(stacks) > 1:
        print("\nMultiple stacks detected:")
        for i, s in enumerate(stacks, 1):
            print(f"  {i}) {s['stack']} -> `{s['test_cmd']}`")
        idx = int(_ask("Pick primary stack number", "1")) - 1
        if 0 <= idx < len(stacks):
            primary = stacks[idx]

    setup_cmd = _ask("Setup command", primary["setup_cmd"])
    test_cmd = _ask("Test command", primary["test_cmd"])
    lint_cmd = _ask("Lint command (optional)", primary["lint_cmd"])
    owner = _ask("GitHub username to ping on escalations (optional)", "")

    default_agent = _pick_role_agent("Fix Agent (default for all roles)")
    diff_review = _ask("Use a DIFFERENT model/provider for Fresh-Context Review Agent? (y/N)", "n").lower().startswith("y")
    review_agent = _pick_role_agent("Fresh-Context Review Agent") if diff_review else {}
    diff_verify = _ask("Use a DIFFERENT model/provider for Verification Agent? (y/N)", "n").lower().startswith("y")
    verify_agent = _pick_role_agent("Verification Agent") if diff_verify else {"max_turns": 20}

    source_in = _ask("Alert source (generic / sentry / datadog)", source).lower()
    trigger_in = _ask("Deploy trigger (deployment_status / push)", trigger).lower()
    hc_url = _ask("Optional boot healthcheck URL (blank to skip)", "")

    summary = install_to_repo(
        target,
        owner=owner,
        agents_cfg={"default": default_agent, "fix": {}, "review": review_agent, "verify": verify_agent},
        source=source_in,
        trigger=trigger_in,
        setup_cmd=setup_cmd,
        lint_cmd=lint_cmd,
        test_cmd=test_cmd,
        healthcheck_url=hc_url,
        skip=skip_set,
        overwrite_config=True,
    )
    print("\n✅ Installed Agentic SRE:")
    print(json.dumps(summary, indent=2))

    # Create GitHub labels if gh is logged in
    if shutil.which("gh"):
        from agentic_sre.poll_incidents import ensure_labels

        if subprocess.run(["gh", "auth", "status"], capture_output=True).returncode == 0:
            ensure_labels()
            print("✅ Ensured GitHub labels (incident, agent-fix, fix-deployed, verified, watching-recurrence, needs-human)")

    print("\nRun `agentic-sre doctor` next to verify your GitHub secrets and setup.")
    return 0
