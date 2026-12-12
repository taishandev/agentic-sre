"""Deterministic CI guardrails enforced outside the LLM.

Never rely solely on prompt instructions for safety invariants:
1. Closing-keyword check: prevents `Fixes #123` or `Resolves PROJ-42` from
   auto-closing an incident before post-deploy verification proves the fix held.
2. Protected-path check: prevents the Fix Agent from modifying workflow files,
   review rules, or user-configured sensitive paths.
3. Verdict validation: enforces a strict JSON verdict contract from Review Agent.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

_CLOSING_KEYWORD_RE = re.compile(
    r"\b(?:fix|fixes|fixed|close|closes|closed|resolve|resolves|resolved)\s+"
    r"(?:#\d+|[A-Z][A-Z0-9_-]{1,20}-\d+)\b",
    re.IGNORECASE,
)

_INCIDENT_REF_RE = re.compile(r"(?im)^\s*incident:\s*#(\d+)\b")


def find_closing_keyword_violations(text: str) -> list[str]:
    """Return any closing-keyword phrases (e.g. `Fixes #42`, `Resolves API-9X`) found."""
    return [m.group(0) for m in _CLOSING_KEYWORD_RE.finditer(text or "")]


def extract_incident_numbers(text: str) -> list[int]:
    """Extract incident issue numbers referenced via `Incident: #<n>` lines."""
    return [int(m.group(1)) for m in _INCIDENT_REF_RE.finditer(text or "")]


def find_protected_path_violations(changed_files: list[str], protected_paths: list[str]) -> list[str]:
    """Return any changed file matching a protected prefix or exact path."""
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
    """Load and validate the Review Agent JSON verdict file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    verdict = str(data.get("verdict") or "").strip().lower()
    if verdict not in {"pass", "comments", "block"}:
        raise ValueError(f"Invalid verdict: {verdict!r} (expected pass | comments | block)")
    return {
        "verdict": verdict,
        "summary": str(data.get("summary") or "").strip(),
        "blocking": [str(item) for item in (data.get("blocking") or [])],
    }


def main() -> None:
    """CLI entrypoint: `guardrails.py check-closing <file>` or `check-paths <protected_csv>`."""
    if len(sys.argv) < 2:
        sys.exit("Usage: guardrails.py <check-closing|check-paths|check-verdict> ...")
    cmd = sys.argv[1]
    if cmd == "check-closing":
        text = sys.stdin.read() if len(sys.argv) < 3 else Path(sys.argv[2]).read_text(encoding="utf-8")
        bad = find_closing_keyword_violations(text)
        if bad:
            print(f"Blocking auto-close phrasing detected: {', '.join(bad)}", file=sys.stderr)
            sys.exit(1)
        print("OK")
    elif cmd == "check-paths":
        protected = [p for p in (sys.argv[2].split(",") if len(sys.argv) > 2 else []) if p.strip()]
        changed = [line.strip() for line in sys.stdin if line.strip()]
        bad = find_protected_path_violations(changed, protected)
        if bad:
            print(f"Protected paths modified: {', '.join(bad)}", file=sys.stderr)
            sys.exit(1)
        print("OK")
    elif cmd == "check-verdict":
        res = parse_verdict_file(sys.argv[2])
        print(json.dumps(res, indent=2))
        if res["verdict"] == "block":
            sys.exit(1)
    else:
        sys.exit(f"Unknown command: {cmd}")


if __name__ == "__main__":
    main()
