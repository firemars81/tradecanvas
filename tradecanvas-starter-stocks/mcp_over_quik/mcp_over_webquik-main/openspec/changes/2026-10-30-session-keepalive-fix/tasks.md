# Tasks: Fix webQUIK session drops and order sell flag

## Implementation

- [x] Disable WebSocket `ping_interval` (set to `None`)
- [x] Add application keepalive via `status_check` after successful auth
- [x] Encode order `sell` as `0|1` in `build_order`
- [x] Merge cash/depo limit rows instead of full replace
- [x] OpenSpec proposal + delta + canonical update
- [x] Switch Cursor/project MCP config to local stdio binary with CA bundle

## Verification

- [x] `build_order(..., sell=True)` produces `"sell": 1`
- [x] Limit-row merge keeps multiple instruments in unit check
- [x] Login holds authenticated state for >60s without `keepalive ping timeout` (live check)
