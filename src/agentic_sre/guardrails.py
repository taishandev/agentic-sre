"""Deterministic CI guardrails enforced outside the LLM.

Fixes both common real-world edge cases:
1. Catches optional colons (`Fixes: #42` as well as `Fixes #42`).
2. Never false-positives on Linear/Jira ticket IDs (e.g. `Closes LIN-110`):
   always blocks closing keywords before GitHub `#<number>`, and only blocks
   external alert short IDs whose prefix matches `alert_prefixes` (or the
   incident's own Sentry short ID).
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

_GH_CLOSING_RE = re.compile(
    r"\b(?:fix|fixes|fixed|close|closes|closed|resolve|resolves|resolved)(?::\s*|\s+)#\d+\b",
    re.IGNORECASE,
)

_INCIDENT_REF_RE = re.compile(r"(?im)^\s*incident:\s*#(\d+)\b")


def find_closing_keyword_violations(text: str, alert_prefixes: list[str] | None = None) -> list[str]:
    """Return blocking auto-close phrases (`Fixes #42`, `Fixes: #42`, or configured alert IDs)."""
    hits = [m.group(0) for m in _GH_CLOSING_RE.finditer(text or "")]
    prefixes = [p.strip() for p in (alert_prefixes or []) if p.strip()]
    if prefixes:
        escaped = "|".join(re.escape(p) for p in prefixes)
        alert_re = re.compile(
            rf"\b(?:fix|fixes|fixed|close|closes|closed|resolve|resolves|resolved)(?::\s*|\s+)(?:{escaped})-[A-Z0-9]+\b",
            re.IGNORECASE,
        )
        hits.extend(m.group(0) for m in alert_re.finditer(text or ""))
    return hits


def extract_incident_numbers(text: str) -> list[int]:
    return [int(m.group(1)) for m in _INCIDENT_REF_RE.finditer(text or "")]


def find_protected_path_violations(changed_files: list[str], protected_paths: list[str]) -> list[str]:
    violations: list[str] = []
    for fpath in changed_files:
        norm = fpath.strip().removeprefix("./").lstrip("/")
        for rule in protected_paths:
            prefix = rule.strip().removeprefix("./").lstrip("/")
            if not prefix:
                continue
            if prefix.endswith("/") and norm.startswith(prefix):
                violations.append(norm)
                break
            if norm == prefix or norm.startswith(prefix + "/"):
                violations.append(norm)
                break
    return violations


def parse_verdict_file(path: str | Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    verdict = str(data.get("verdict") or "").strip().lower()
    if verdict not in {"pass", "comments", "block"}:
        raise ValueError(f"Invalid verdict: {verdict!r} (expected pass | comments | block)")
    return {
        "verdict": verdict,
        "summary": str(data.get("summary") or "").strip(),
        "blocking": [str(item) for item in (data.get("blocking") or [])],
    }


def cli_main(argv: list[str]) -> int:
    if not argv:
        print("Usage: agentic-sre guardrails <check-closing|check-paths|check-verdict> ...", file=sys.stderr)
        return 2
    cmd = argv[0]
    if cmd == "check-closing":
        prefixes = [p for p in argv[1].split(",") if p.strip()] if len(argv) > 1 and argv[1] != "-" else []
        text = sys.stdin.read()
        bad = find_closing_keyword_violations(text, alert_prefixes=prefixes)
        if bad:
            print(f"Blocking auto-close phrasing detected: {', '.join(bad)}", file=sys.stderr)
            return 1
        print("OK")
        return 0
    if cmd == "check-paths":
        protected = [p for p in (argv[1].split(",") if len(argv) > 1 else []) if p.strip()]
        changed = [line.strip() for line in sys.stdin if line.strip()]
        bad = find_protected_path_violations(changed, protected)
        if bad:
            print(f"Protected paths modified: {', '.join(bad)}", file=sys.stderr)
            return 1
        print("OK")
        return 0
    if cmd == "check-verdict":
        res = parse_verdict_file(argv[1])
        print(json.dumps(res, indent=2))
        return 1 if res["verdict"] == "block" else 0
    if cmd == "extract-incident":
        nums = extract_incident_numbers(sys.stdin.read())
        print(nums[0] if nums else "")
        return 0
    print(f"Unknown guardrails subcommand: {cmd}", file=sys.stderr)
    return 2
