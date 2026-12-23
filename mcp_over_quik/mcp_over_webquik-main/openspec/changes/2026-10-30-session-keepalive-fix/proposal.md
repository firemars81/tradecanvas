# Proposal: Fix webQUIK session drops and order sell flag

## Why

Live sessions were dropped with `keepalive ping timeout` because the client sent WebSocket protocol pings every 20s and closed when webQUIK did not answer. Separately, JSON `sell: true` was accepted as a buy, and depo book updates overwrote earlier rows so stock positions (e.g. SBER) disappeared from limits.

## What

- Disable WebSocket protocol pings; keep the session alive with application `status_check` every 60s after auth
- Send order `sell` as `0|1` integers
- Merge cash/depo limit rows by stable keys instead of replacing the whole list
- Point Cursor MCP (`~/.cursor/mcp.json` and project `.mcp.json`) at local stdio `mcp-over-quik` so the keepalive fix is used without waiting for remote deploy

## Impact

- **Затронутые spec-домены:** `webquik-mcp`
- **Код:** `src/mcp_over_quik/client.py`, `src/mcp_over_quik/protocol.py`
- **Риски:** without protocol pings, idle middleboxes could still drop long sockets; app keepalive mitigates this

## Out of scope

- Redeploy of remote MCP k8s service (local/code fix only until deploy)
- Changing SMS/PIN login UX
