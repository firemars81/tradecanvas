# webQUIK MCP

MCP server for Sberbank webQUIK (broker terminal).

## Before trading or portfolio tools

1. Call `login` without arguments. The broker login and password come from the MCP settings
   (`WEBQUIK_LOGIN`, `WEBQUIK_PASSWORD`). Do not ask the user to type the password in chat.
   On a shared HTTP server these settings are ignored and `login` needs both arguments.
2. If the response is `pin_required`, call `submit_pin` with the SMS code.
3. Use `session_status` to verify the session.

## Orders

- Confirm instrument, side, quantity (in lots) and price with the user before `webquik_send_order`.
- `status=unknown` means the order may already be placed. Never resend it: check
  `webquik_get_orders` and `webquik_get_trades` first.

## Common tools

- `login`, `submit_pin`, `logout`, `session_status`
- `webquik_get_portfolio`, `webquik_get_orders`, `webquik_get_quotes`
- `webquik_search_securities`, `webquik_send_order`, `webquik_cancel_order`

## Remote MCP

MCP endpoint: `https://mcp.example.com/mcp`. Every user needs a personal token in `WEBQUIK_MCP_TOKEN`.

```bash
curl -fsSL https://mcp.example.com/claude/mcp.json -o .mcp.json
```
