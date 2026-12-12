"""Zero-dependency loader for agentic-sre.json with per-role LLM/runner routing.

Every SRE role (`fix`, `review`, `verify`) can independently pick its own runner,
model, API base URL, and API key environment variable:

  Supported runners:
    - `claude`        -> Claude Code CLI (`CLAUDE_CODE_OAUTH_TOKEN` or `ANTHROPIC_API_KEY`)
    - `antigravity`   -> Google Antigravity headless CLI (`agy`, `GEMINI_API_KEY`)
    - `codex`         -> OpenAI Codex CLI (`OPENAI_API_KEY`)
    - `openai-compat` -> Built-in zero-dep tool-calling agent for ANY OpenAI-compatible
                         endpoint (OpenAI, DeepSeek, OpenRouter, Gemini, Groq, Together,
                         Ollama, vLLM, Modal, self-hosted GPUs)
    - `litellm`       -> Universal 100+ provider adapter via `litellm` (Bedrock, Vertex,
                         Azure, Anthropic, DeepSeek, Kimi, Qwen, Ollama, etc.)
    - `custom`        -> Any external CLI agent (`opencode`, `aider`, etc.) via `custom_cmd`
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

PRESET_ENDPOINTS: dict[str, dict[str, str]] = {
    "openai": {"base_url": "https://api.openai.com/v1", "api_key_env": "OPENAI_API_KEY"},
    "deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key_env": "DEEPSEEK_API_KEY"},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "api_key_env": "OPENROUTER_API_KEY"},
    "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai", "api_key_env": "GEMINI_API_KEY"},
    "groq": {"base_url": "https://api.groq.com/openai/v1", "api_key_env": "GROQ_API_KEY"},
    "together": {"base_url": "https://api.together.xyz/v1", "api_key_env": "TOGETHER_API_KEY"},
    "ollama": {"base_url": "http://localhost:11434/v1", "api_key_env": "OLLAMA_API_KEY"},
}

DEFAULT_ROLE_CONFIG: dict[str, Any] = {
    "runner": "claude",
    "model": "",
    "base_url": "",
    "api_key_env": "",
    "custom_cmd": "",
    "max_turns": 45,
}

DEFAULT_CONFIG: dict[str, Any] = {
    "agents": {
        "default": {
            "runner": "claude",
            "model": "",
            "base_url": "",
            "api_key_env": "",
            "custom_cmd": "",
            "max_turns": 50,
        },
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
        "default_branch": "main",
        "owner": "",
        "setup_cmd": "",
        "lint_cmd": "",
        "test_cmd": "",
        "protected_paths": [".github/", "agentic-sre.json"],
    },
    "source": {
        "type": "generic",
        "alert_prefixes": [],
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
        "trigger": "deployment_status",
        "environment": "production",
        "smoke_cmd": "",
        "log_cmd": "",
        "ready_cmd": "",
        "healthcheck_url": "",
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


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], val)
        else:
            merged[key] = val
    return merged


def _upgrade_legacy_agent_block(raw: dict[str, Any]) -> dict[str, Any]:
    """Backwards-compat support for v0.1 `agent` block."""
    if "agent" not in raw or "agents" in raw:
        return raw
    old = raw["agent"]
    upgraded = dict(raw)
    upgraded["agents"] = {
        "default": {
            "runner": old.get("provider", "claude"),
            "model": old.get("model", ""),
            "custom_cmd": old.get("custom_cmd", ""),
            "max_turns": old.get("fix_max_turns", 50),
        },
        "fix": {"max_turns": old.get("fix_max_turns", 60)},
        "review": {
            **({"runner": old["review_provider"]} if old.get("review_provider") else {}),
            "max_turns": old.get("review_max_turns", 45),
        },
        "verify": {"max_turns": 20},
    }
    upgraded["policy"] = {
        "max_fix_attempts": old.get("max_fix_attempts", 2),
        "max_incidents_per_hour": old.get("max_incidents_per_hour", 3),
        "auto_merge": old.get("auto_merge", False),
        "auto_revise_on_review_block": old.get("auto_revise_on_review_block", True),
    }
    return upgraded


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load agentic-sre.json merged over DEFAULT_CONFIG."""
    cfg_path = Path(path or os.environ.get("AGENTIC_SRE_CONFIG", "agentic-sre.json"))
    if not cfg_path.is_file():
        return json.loads(json.dumps(DEFAULT_CONFIG))
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{cfg_path} must contain a JSON object")
    raw = _upgrade_legacy_agent_block(raw)
    return _deep_merge(DEFAULT_CONFIG, raw)


def get_role_config(cfg: dict[str, Any], role: str) -> dict[str, Any]:
    """Resolve effective runner/model/endpoint config for `fix`, `review`, or `verify`."""
    agents = cfg.get("agents") or {}
    default_blk = _deep_merge(DEFAULT_ROLE_CONFIG, agents.get("default") or {})
    role_blk = {k: v for k, v in (agents.get(role) or {}).items() if v not in ("", None)}
    resolved = _deep_merge(default_blk, role_blk)

    # Convenience: allow shorthand runners like "deepseek", "openrouter", "ollama", "openai", "gemini", "groq"
    runner = str(resolved.get("runner") or "claude").lower().strip()
    if runner in PRESET_ENDPOINTS:
        preset = PRESET_ENDPOINTS[runner]
        resolved["runner"] = "openai-compat"
        if not resolved.get("base_url"):
            resolved["base_url"] = preset["base_url"]
        if not resolved.get("api_key_env"):
            resolved["api_key_env"] = preset["api_key_env"]
    else:
        resolved["runner"] = runner
    return resolved


def get_owner(cfg: dict[str, Any]) -> str:
    owner = os.environ.get("SRE_OWNER") or cfg.get("repo", {}).get("owner") or ""
    return owner.strip().lstrip("@")
