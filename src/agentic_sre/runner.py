"""Universal LLM-agnostic agent runner (`agentic-sre run <fix|review|verify>`).

Each role (`fix`, `review`, `verify`) independently picks its own runner + model
in `agentic-sre.json`:
  - `openai-compat` (or shorthand `deepseek`, `openrouter`, `gemini`, `openai`,
    `groq`, `together`, `ollama`): zero-dependency tool-calling loop against ANY
    OpenAI-compatible `/chat/completions` endpoint!
  - `litellm`: 100+ LLM providers via `litellm` (Anthropic, Bedrock, Vertex,
    Azure, DeepSeek, Kimi, Qwen, Ollama, OpenRouter, etc.).
  - `claude`: Claude Code CLI (`CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY`).
  - `antigravity`: Google Antigravity headless CLI (`agy -p`, `GEMINI_API_KEY`).
  - `codex`: OpenAI Codex CLI (`codex exec`, `OPENAI_API_KEY`).
  - `custom`: any CLI command reading `$SRE_PROMPT_FILE`.

Security hardening (enforced deterministically in Python for tool loops):
  - `write_file` / `edit_file` reject writes to `repo.protected_paths` (e.g. `.github/`, `agentic-sre.json`).
  - `review` and `verify` roles can only write to `VERDICT_FILE`, never tracked repo files.
  - `run_command` enforces a strict prefix allowlist (blocks arbitrary `python3`, `gh api`, `curl | sh`).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any, Callable

from agentic_sre.config import get_role_config, load_config
from agentic_sre.guardrails import find_protected_path_violations

# Safe scoped command prefixes for tool-calling agents reading untrusted alerts.
_FIX_CMD_ALLOW = (
    "git ",
    "gh issue view ",
    "gh issue comment ",
    "gh issue edit ",
    "gh pr create ",
    "gh pr list ",
    "gh pr view ",
    "npm ",
    "pnpm ",
    "yarn ",
    "bun ",
    "pytest",
    "uv run ",
    ".venv/bin/pytest",
    ".venv/bin/ruff",
    "ruff ",
    "make ",
    "go test",
    "go vet",
    "cargo test",
    "cargo clippy",
    "cargo check",
)

_READONLY_CMD_ALLOW = (
    "git diff",
    "git log",
    "git show",
    "git status",
    "gh pr view ",
    "gh pr diff ",
    "gh pr comment ",
    "gh issue view ",
    "gh issue comment ",
    "gh issue edit ",
)

_SHELL_META_RE = re.compile(r"[;&|`$<>]|\n")
_FORBIDDEN_SUBSTRINGS = ("git -c ", "git config ", "git push --force", "git push -f")


def command_is_allowed(cmd: str, role: str, extra_cmds: list[str] | None = None) -> bool:
    """Strict command allowlist: rejects shell chaining/injection and arbitrary interpreters."""
    s = cmd.strip()
    if not s:
        return False
    # Exact owner-configured lint/test commands from agentic-sre.json are allowed for fix role.
    if role == "fix":
        for extra in extra_cmds or []:
            ex = extra.strip()
            if ex and s == ex:
                return True
    if _SHELL_META_RE.search(s):
        return False
    if any(bad in s for bad in _FORBIDDEN_SUBSTRINGS):
        return False
    allowed = _FIX_CMD_ALLOW if role == "fix" else _READONLY_CMD_ALLOW
    return any(s == p.strip() or s.startswith(p) for p in allowed)


def _tool_specs(role: str) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "Read a file from the repository (relative path).",
                "parameters": {
                    "type": "object",
                    "properties": {"path": {"type": "string"}, "start_line": {"type": "integer"}, "end_line": {"type": "integer"}},
                    "required": ["path"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "search_files",
                "description": "Search repository files with a regex pattern.",
                "parameters": {
                    "type": "object",
                    "properties": {"pattern": {"type": "string"}, "glob": {"type": "string"}},
                    "required": ["pattern"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "run_command",
                "description": "Run an allowlisted git, gh, lint, or test command (no shell chaining).",
                "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]},
            },
        },
    ]
    if role == "fix":
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": "write_file",
                    "description": "Write or replace a repository file (protected paths are blocked).",
                    "parameters": {
                        "type": "object",
                        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                        "required": ["path", "content"],
                    },
                },
            }
        )
    elif role == "review":
        tools.append(
            {
                "type": "function",
                "function": {
                    "name": "write_verdict",
                    "description": "Write the mandatory JSON review verdict (`pass` | `comments` | `block`).",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "verdict": {"type": "string", "enum": ["pass", "comments", "block"]},
                            "summary": {"type": "string"},
                            "blocking": {"type": "array", "items": {"type": "string"}},
                        },
                        "required": ["verdict", "summary", "blocking"],
                    },
                },
            }
        )
    return tools


def execute_tool(
    name: str,
    args: dict[str, Any],
    *,
    role: str,
    repo_root: Path,
    protected_paths: list[str],
    extra_cmds: list[str],
    verdict_file: Path | None = None,
) -> str:
    if name == "read_file":
        rel = str(args.get("path") or "").lstrip("/")
        p = (repo_root / rel).resolve()
        if not p.is_relative_to(repo_root.resolve()) or not p.is_file():
            return f"Error: file not found or outside repo: {rel}"
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, int(args.get("start_line") or 1))
        end = min(len(lines), int(args.get("end_line") or min(len(lines), start + 250)))
        return "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, end + 1))[:16000]

    if name == "search_files":
        pat = str(args.get("pattern") or "")
        if not pat:
            return "Error: empty pattern"
        cmd = ["git", "-C", str(repo_root), "grep", "-n", "-E", pat]
        if args.get("glob"):
            cmd.extend(["--", str(args["glob"])])
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return (res.stdout or "No matches.")[:12000]

    if name == "write_file":
        if role != "fix":
            return "Error: write_file is only allowed for the fix role."
        rel = str(args.get("path") or "").lstrip("/")
        if find_protected_path_violations([rel], protected_paths):
            return f"Error: `{rel}` is a protected path and cannot be modified by Agentic SRE."
        p = (repo_root / rel).resolve()
        if not p.is_relative_to(repo_root.resolve()):
            return f"Error: path escapes repo root: {rel}"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(args.get("content") or ""), encoding="utf-8")
        return f"Wrote {rel}"

    if name == "write_verdict":
        if not verdict_file:
            return "Error: no verdict_file configured"
        payload = {
            "verdict": str(args.get("verdict") or "block").lower(),
            "summary": str(args.get("summary") or ""),
            "blocking": [str(x) for x in (args.get("blocking") or [])],
        }
        verdict_file.parent.mkdir(parents=True, exist_ok=True)
        verdict_file.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        return f"Saved verdict `{payload['verdict']}` to {verdict_file}"

    if name == "run_command":
        cmd_str = str(args.get("command") or "").strip()
        if not command_is_allowed(cmd_str, role, extra_cmds=extra_cmds):
            return f"Error: command blocked by safety allowlist: {cmd_str}"
        try:
            is_owner_extra = role == "fix" and any(cmd_str == (ex or "").strip() for ex in extra_cmds)
            if is_owner_extra and _SHELL_META_RE.search(cmd_str):
                res = subprocess.run(["bash", "-c", cmd_str], cwd=str(repo_root), capture_output=True, text=True, timeout=300)
            else:
                argv = shlex.split(cmd_str)
                res = subprocess.run(argv, cwd=str(repo_root), capture_output=True, text=True, timeout=300)
            out = f"exit={res.returncode}\n{res.stdout}\n{res.stderr}".strip()
            return out[:14000]
        except Exception as exc:  # noqa: BLE001
            return f"Error running command: {exc}"

    return f"Error: unknown tool {name}"


def _call_openai_compat(
    base_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
) -> dict[str, Any]:
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    payload = {"model": model, "messages": messages, "tools": tools, "tool_choice": "auto"}
    headers = {"Content-Type": "application/json", "User-Agent": "agentic-sre"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=180) as resp:
        data = json.load(resp)
    return data["choices"][0]["message"]


def _call_litellm(model: str, base_url: str, api_key: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> dict[str, Any]:
    try:
        import litellm  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("Install litellm extra to use `runner: 'litellm'`: pip install 'agentic-sre[litellm]'") from exc
    kwargs: dict[str, Any] = {"model": model, "messages": messages, "tools": tools, "tool_choice": "auto"}
    if base_url:
        kwargs["api_base"] = base_url
    if api_key:
        kwargs["api_key"] = api_key
    resp = litellm.completion(**kwargs)
    msg = resp.choices[0].message
    out: dict[str, Any] = {"role": "assistant", "content": msg.content or ""}
    if getattr(msg, "tool_calls", None):
        out["tool_calls"] = [
            {
                "id": tc.id,
                "type": "function",
                "function": {"name": tc.function.name, "arguments": tc.function.arguments},
            }
            for tc in msg.tool_calls
        ]
    return out


def run_tool_loop(
    *,
    prompt: str,
    role: str,
    role_cfg: dict[str, Any],
    cfg: dict[str, Any],
    repo_root: Path,
    verdict_file: Path | None = None,
    llm_call: Callable[[list[dict[str, Any]], list[dict[str, Any]]], dict[str, Any]] | None = None,
) -> str:
    """Universal multi-turn tool-calling agent loop (works with ANY OpenAI-compat or LiteLLM model)."""
    max_turns = int(role_cfg.get("max_turns") or 40)
    tools = _tool_specs(role)
    protected = list(cfg.get("repo", {}).get("protected_paths") or [".github/", "agentic-sre.json"])
    extra_cmds = [
        str(cfg.get("repo", {}).get(k) or "")
        for k in ("lint_cmd", "test_cmd")
        if cfg.get("repo", {}).get(k)
    ]

    if llm_call is None:
        runner = role_cfg["runner"]
        model = str(role_cfg.get("model") or "")
        base_url = str(role_cfg.get("base_url") or "")
        key_env = str(role_cfg.get("api_key_env") or "")
        api_key = (os.environ.get(key_env) or os.environ.get("LLM_API_KEY") or "").strip() if key_env else (os.environ.get("LLM_API_KEY") or "").strip()
        if not model:
            raise ValueError(f"agents.{role}.model is required for runner={runner!r}")
        if runner == "litellm":
            llm_call = lambda msgs, tls: _call_litellm(model, base_url, api_key, msgs, tls)
        else:
            if not base_url:
                raise ValueError(f"agents.{role}.base_url is required for runner='openai-compat'")
            llm_call = lambda msgs, tls: _call_openai_compat(base_url, api_key, model, msgs, tls)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "You are an autonomous production SRE engineer. Follow all safety and untrusted-data rules strictly."},
        {"role": "user", "content": prompt},
    ]

    last_text = ""
    for turn in range(1, max_turns + 1):
        assistant_msg = llm_call(messages, tools)
        messages.append(assistant_msg)
        last_text = str(assistant_msg.get("content") or "")
        tool_calls = assistant_msg.get("tool_calls") or []
        if not tool_calls:
            print(f"[agentic-sre:{role}] completed in {turn} turn(s)", file=sys.stderr)
            return last_text
        for tc in tool_calls:
            fn = tc.get("function") or {}
            fname = str(fn.get("name") or "")
            raw_args = fn.get("arguments") or "{}"
            try:
                parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            except json.JSONDecodeError:
                parsed_args = {}
            result = execute_tool(
                fname,
                parsed_args,
                role=role,
                repo_root=repo_root,
                protected_paths=protected,
                extra_cmds=extra_cmds,
                verdict_file=verdict_file,
            )
            messages.append({"role": "tool", "tool_call_id": tc.get("id", f"call_{turn}"), "content": result})

    print(f"[agentic-sre:{role}] reached max_turns={max_turns}", file=sys.stderr)
    return last_text


def run_role(
    role: str,
    *,
    prompt: str,
    repo_root: Path | None = None,
    verdict_file: Path | None = None,
) -> int:
    """Dispatch `fix`, `review`, or `verify` to whatever runner/LLM is configured in agentic-sre.json."""
    root = (repo_root or Path.cwd()).resolve()
    cfg = load_config(root / "agentic-sre.json")
    role_cfg = get_role_config(cfg, role)
    runner = role_cfg["runner"]
    model = str(role_cfg.get("model") or "")
    print(f"[agentic-sre] role={role} runner={runner} model={model or 'default'}", file=sys.stderr)

    if runner in {"openai-compat", "litellm"}:
        out = run_tool_loop(
            prompt=prompt,
            role=role,
            role_cfg=role_cfg,
            cfg=cfg,
            repo_root=root,
            verdict_file=verdict_file,
        )
        print(out)
        return 0

    if runner == "antigravity":
        import shutil

        agy_bin = shutil.which("agy") or str(Path.home() / ".local" / "bin" / "agy")
        if not Path(agy_bin).is_file():
            subprocess.run("curl -fsSL https://antigravity.google/cli/install.sh | bash", shell=True, check=True)
            agy_bin = str(Path.home() / ".local" / "bin" / "agy")
        # Only switch to API-key mode when GEMINI_API_KEY is explicitly provided;
        # on self-hosted runners signed into Google AI Pro/Ultra, preserve the keyring session!
        if (os.environ.get("GEMINI_API_KEY") or "").strip():
            settings_dir = Path.home() / ".gemini" / "antigravity-cli"
            settings_dir.mkdir(parents=True, exist_ok=True)
            (settings_dir / "settings.json").write_text('{"modelProvider":"gemini"}\n', encoding="utf-8")
        cmd = [agy_bin, "-p", prompt, "--output-format", "json", "--print-timeout", "30m", "--dangerously-skip-permissions"]
        if model:
            cmd.extend(["--model", model])
        res = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True)
        print(res.stdout)
        if res.returncode != 0:
            print(res.stderr, file=sys.stderr)
        return res.returncode

    if runner == "codex":
        sandbox = "workspace-write" if role in {"fix", "review"} else "read-only"
        cmd = ["codex", "exec", "--sandbox", sandbox]
        if model:
            cmd.extend(["--model", model])
        cmd.append(prompt)
        return subprocess.run(cmd, cwd=str(root)).returncode

    if runner == "claude":
        # Scoped allowlist: NO arbitrary python3 or gh api!
        allowed = (
            "mcp__sentry,Read,Edit,Write,Glob,Grep,Bash(git:*),Bash(gh issue view:*),Bash(gh issue comment:*),"
            "Bash(gh issue edit:*),Bash(gh pr create:*),Bash(gh pr list:*),Bash(gh pr view:*),"
            "Bash(npm:*),Bash(pnpm:*),Bash(yarn:*),Bash(bun:*),Bash(pytest:*),Bash(uv run:*),Bash(.venv/bin/pytest:*),"
            "Bash(.venv/bin/ruff:*),Bash(make:*),Bash(go test:*),Bash(go vet:*),Bash(cargo test:*),Bash(cargo clippy:*)"
            if role == "fix"
            else "mcp__sentry,Read,Write,Glob,Grep,Bash(git diff:*),Bash(git log:*),Bash(git show:*),"
            "Bash(gh pr view:*),Bash(gh pr diff:*),Bash(gh pr comment:*),Bash(gh issue view:*),Bash(gh issue comment:*)"
        )
        cmd = [
            "claude",
            "-p",
            prompt,
            "--max-turns",
            str(role_cfg.get("max_turns") or 45),
            "--allowedTools",
            allowed,
            "--disallowedTools",
            "mcp__sentry__update_issue",
        ]
        if model:
            cmd.extend(["--model", model])
        return subprocess.run(cmd, cwd=str(root)).returncode

    if runner == "custom":
        custom_cmd = str(role_cfg.get("custom_cmd") or "").strip()
        if not custom_cmd:
            raise ValueError(f"agents.{role}.custom_cmd is required when runner='custom'")
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as tf:
            tf.write(prompt)
            prompt_path = tf.name
        try:
            env = {**os.environ, "SRE_PROMPT_FILE": prompt_path, "SRE_ROLE": role}
            return subprocess.run(["bash", "-c", custom_cmd], cwd=str(root), env=env).returncode
        finally:
            Path(prompt_path).unlink(missing_ok=True)

    raise ValueError(f"Unsupported runner: {runner!r}")
