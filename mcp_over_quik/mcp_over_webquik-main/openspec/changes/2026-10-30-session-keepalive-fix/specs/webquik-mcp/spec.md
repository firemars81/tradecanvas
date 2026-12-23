# webquik-mcp — Delta Spec

Change: `2026-10-30-session-keepalive-fix`

## ADDED Requirements

### Requirement: Session keepalive without protocol pings

The system SHALL connect to webQUIK with WebSocket protocol pings disabled (`ping_interval=None`). After successful authentication (login or submit_pin), the client SHALL periodically send application status-check messages to keep the session alive and SHALL stop that loop on disconnect or read-loop failure.

#### Scenario: No protocol ping timeout

- GIVEN an authenticated webQUIK session
- WHEN more than 20 seconds pass without user tool calls
- THEN the WebSocket is not closed due to keepalive ping timeout
- AND the client may send status-check (msgid for status) on an interval

#### Scenario: Keepalive stops on logout

- GIVEN an authenticated session with keepalive running
- WHEN logout or disconnect is called
- THEN the keepalive task is cancelled
- AND the WebSocket is closed

### Requirement: Depo and cash limit merge

The system SHALL merge streamed cash and depo limit updates by stable keys so later rows do not erase earlier instruments in the in-memory session.

#### Scenario: Multiple depo instruments retained

- GIVEN an authenticated session
- WHEN book depo limits receives SBER then USD000000TOD updates
- THEN both instruments remain available in the limits result

## MODIFIED Requirements

### Requirement: Trading operations

The system SHALL expose MCP tools to send and cancel orders via msgid 12000 and 12100. Order payloads SHALL encode `sell` and `isMarket` as integers `0` or `1` (not JSON booleans).

#### Scenario: Send limit order

- GIVEN an authenticated session
- WHEN webquik_send_order is called with side=buy and order_type=limit
- THEN msgid 12000 is sent with order parameters
- AND `sell` is `0` and `isMarket` is `0`
- AND result from msgid 22000 is returned

#### Scenario: Send market sell order

- GIVEN an authenticated session
- WHEN webquik_send_order is called with side=sell and order_type=market
- THEN msgid 12000 is sent with `sell` equal to `1` and `isMarket` equal to `1`
- AND result from msgid 22000 is returned

#### Scenario: Cancel order

- GIVEN an active order number
- WHEN webquik_cancel_order is called
- THEN msgid 12100 is sent
- AND result from msgid 22100 is returned
