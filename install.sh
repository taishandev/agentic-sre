#!/usr/bin/env sh
set -eu

# One-line CLI installer for Agentic SRE:
#   curl -sSL https://raw.githubusercontent.com/taishandev/agentic-sre/main/install.sh | sh
REPO_SPEC="git+https://github.com/taishandev/agentic-sre.git"

if command -v uvx >/dev/null 2>&1; then
  exec uvx --from "$REPO_SPEC" agentic-sre setup "$@"
fi

if command -v pipx >/dev/null 2>&1; then
  exec pipx run --spec "$REPO_SPEC" agentic-sre setup "$@"
fi

python3 -m pip install --user --quiet "$REPO_SPEC"
exec python3 -m agentic_sre.cli setup "$@"
