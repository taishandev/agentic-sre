"""Zero-dependency loader for agentic-sre.json with safe defaults."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "agent": {
        "provider": "claude",
        "review_provider": "",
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
        "default_branch": "main",
        "owner": "",
        "setup_cmd": "",
        "lint_cmd": "",
        "test_cmd": "",
        "protected_paths": [".github/", "agentic-sre.json"],
    },
    "source": {
        "type": "generic",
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


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load agentic-sre.json merged over DEFAULT_CONFIG."""
    cfg_path = Path(path or os.environ.get("AGENTIC_SRE_CONFIG", "agentic-sre.json"))
    if not cfg_path.is_file():
        return json.loads(json.dumps(DEFAULT_CONFIG))
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{cfg_path} must contain a JSON object")
    return _deep_merge(DEFAULT_CONFIG, raw)


def get_owner(cfg: dict[str, Any]) -> str:
    """Resolve owner GitHub login from env override or config."""
    owner = os.environ.get("SRE_OWNER") or cfg.get("repo", {}).get("owner") or ""
    return owner.strip().lstrip("@")
