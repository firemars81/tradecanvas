#!/usr/bin/env bash
# Register webquik MCP in Claude Code (project scope).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCOPE="${SCOPE:-project}"
MODE="${MODE:-local}"

if ! command -v claude >/dev/null 2>&1; then
  echo "claude CLI not found. Install Claude Code: https://code.claude.com/docs" >&2
  exit 1
fi

case "$MODE" in
  remote)
    : "${WEBQUIK_MCP_URL:?Set WEBQUIK_MCP_URL to your own server, e.g. https://mcp.example.com/mcp}"
    JSON="{\"type\":\"http\",\"url\":\"$WEBQUIK_MCP_URL\",\"headers\":{\"Authorization\":\"Bearer \${WEBQUIK_MCP_TOKEN}\"},\"timeout\":120000}"
    claude mcp add-json webquik "$JSON" --scope "$SCOPE"
    echo "Set your personal token in WEBQUIK_MCP_TOKEN before starting Claude Code."
    ;;
  local)
    BIN="${WEBQUIK_MCP_BIN:-$ROOT/.venv/bin/mcp-over-quik}"
    CA="${WEBQUIK_CA_BUNDLE:-$ROOT/certs/sberca-chain.pem}"
    JSON=$(cat <<EOF
{"command":"$BIN","env":{"WEBQUIK_CA_BUNDLE":"$CA","WEBQUIK_LOGIN":"\${WEBQUIK_LOGIN:-}","WEBQUIK_PASSWORD":"\${WEBQUIK_PASSWORD:-}"}}
EOF
)
    claude mcp add-json webquik-local "$JSON" --scope "$SCOPE"
    echo "Set WEBQUIK_LOGIN and WEBQUIK_PASSWORD in the environment before starting Claude Code."
    ;;
  *)
    echo "MODE must be remote or local" >&2
    exit 1
    ;;
esac

echo "Installed. Check: claude mcp list"
