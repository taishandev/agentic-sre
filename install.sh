#!/usr/bin/env sh
set -eu

# One-line installer for Agentic SRE:
#   curl -sSL https://raw.githubusercontent.com/taishandev/agentic-sre/main/install.sh | sh
python3 - "$@" <<'PY'
import urllib.request

URL = "https://raw.githubusercontent.com/taishandev/agentic-sre/main/skills/agentic-sre/scripts/install.py"
code = urllib.request.urlopen(URL, timeout=20).read().decode("utf-8")
exec(compile(code, "install.py", "exec"), {"__name__": "__main__", "__file__": "install.py"})
PY
