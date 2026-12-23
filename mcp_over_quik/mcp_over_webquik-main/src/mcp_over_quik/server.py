"""MCP server exposing webQUIK (webquik.sberbank.ru) to AI agents."""

from __future__ import annotations

import functools
import json
import logging
import os
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.context import Context
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from .auth import http_auth_options
from .client import ConnectionState, WebQuikClient, WebQuikError
from .downloads import register_claude_download_routes
from .sessions import SessionStore

logging.basicConfig(level=logging.INFO)
# На уровне INFO библиотека пишет в журнал session id клиентов
logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def _lifespan(_server: MCPServer):
    async with SessionStore() as store:
        yield {"store": store}


mcp = MCPServer(
    "webquik",
    instructions=(
        "MCP server for Sberbank webQUIK trading terminal (webquik.sberbank.ru). "
        "Each user has their own session. "
        "Call login first. If the broker credentials are configured on this computer, "
        "call it without arguments and never ask the user for the password. "
        "If login returns pin_required, call submit_pin. "
        "Use logout when finished."
    ),
    lifespan=_lifespan,
    **http_auth_options(),
)

_STORE_KEY = "store"


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def _webquik_host() -> str:
    return os.environ.get("WEBQUIK_HOST", "webquik.sberbank.ru")


def _is_http() -> bool:
    return os.environ.get("MCP_TRANSPORT", "stdio") == "streamable-http"


def _session_key() -> str:
    """Чья это сессия брокера. По HTTP - только по токену, общего ключа быть не должно."""
    if not _is_http():
        return "local"
    token = get_access_token()
    if token is None:
        raise ToolError("Нет токена доступа к MCP-серверу")
    return f"user:{token.client_id}"


def _credentials(login: str | None, password: str | None) -> tuple[str, str]:
    if not _is_http():
        # В общем HTTP-сервере эти переменные не читаем: счёт достался бы всем
        login = login or _env("WEBQUIK_LOGIN")
        password = password or _env("WEBQUIK_PASSWORD")
    if not login or not password:
        raise ToolError("Нет логина или пароля. Задайте WEBQUIK_LOGIN и WEBQUIK_PASSWORD в настройках MCP.")
    return login, password


def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    return "" if value.startswith("${") else value  # незаполненная настройка .mcpb


def _max_order_lots() -> int:
    return int(float(_env("MAX_ORDER_LOTS") or 0))


def tool(func: Callable[..., Awaitable[str]]) -> Callable[..., Awaitable[str]]:
    """Регистрирует инструмент и передаёт агенту текст ожидаемых ошибок.

    Прочие исключения MCP SDK скрывает, и агент видел бы только «Error executing tool».
    """

    @functools.wraps(func)
    async def wrapper(*args: Any, **kwargs: Any) -> str:
        try:
            return await func(*args, **kwargs)
        except WebQuikError as exc:
            raise ToolError(str(exc)) from exc

    return mcp.tool()(wrapper)


def _table(name: str, rows: Any, received: bool) -> dict[str, Any]:
    result: dict[str, Any] = {name: rows}
    if not received:
        result["warning"] = (
            f"webQUIK не прислал таблицу {name}. Она может быть пустой, но это не подтверждено."
        )
    return result


def _store(ctx: Context) -> SessionStore:
    lifespan = ctx.request_context.lifespan_context
    if not isinstance(lifespan, dict) or _STORE_KEY not in lifespan:
        raise RuntimeError("Session store is not initialized")
    return lifespan[_STORE_KEY]


async def _client_for(ctx: Context) -> WebQuikClient:
    client = await _store(ctx).get(_session_key())
    if client is None:
        raise ToolError("Сессии webQUIK нет. Сначала вызовите login.")
    return client


def _require_auth(client: WebQuikClient) -> None:
    if client.session.state != ConnectionState.AUTHENTICATED:
        raise ToolError(f"Вход не выполнен (состояние {client.session.state.value}). Вызовите login.")


@tool
async def login(
    ctx: Context,
    login: str | None = None,
    password: str | None = None,
    lang: str = "ru",
) -> str:
    """Open a personal webQUIK session.

    Required before any trading or market-data tools. If WEBQUIK_LOGIN and
    WEBQUIK_PASSWORD are configured, call without arguments. Otherwise pass the
    user's own broker login (starts with 4) and password. Returns pin_required
    if SMS confirmation is needed — then call submit_pin.
    """
    login, password = _credentials(login, password)
    client = await _store(ctx).replace(_session_key(), _webquik_host())
    return _json(await client.login(login, password, lang=lang))


@tool
async def submit_pin(pin: str, ctx: Context) -> str:
    """Submit SMS/PIN code after login returned pin_required."""
    client = await _client_for(ctx)
    return _json(await client.submit_pin(pin))


@tool
async def logout(ctx: Context) -> str:
    """Logout from webQUIK and close the session."""
    removed = await _store(ctx).remove(_session_key())
    return _json({"status": "disconnected", "had_session": removed})


@tool
async def session_status(ctx: Context) -> str:
    """Return the current webQUIK session state."""
    client = await _store(ctx).get(_session_key())
    snapshot: dict[str, Any] = {"has_session": client is not None}
    if client is None:
        snapshot["state"] = "no_session"
        return _json(snapshot)

    snapshot.update(client.snapshot())
    try:
        if client.session.state == ConnectionState.AUTHENTICATED:
            snapshot["ping"] = await client.status_check()
    except WebQuikError as exc:
        snapshot["ping_error"] = str(exc)
    return _json(snapshot)


@tool
async def webquik_list_classes(ctx: Context) -> str:
    """List instrument classes available after login (e.g. TQBR for MOEX equities)."""
    client = await _client_for(ctx)
    _require_auth(client)
    classes = [
        {
            "class_code": c.get("ccode"),
            "class_name": c.get("cname"),
            "securities_count": len(c.get("secList") or []),
        }
        for c in client.list_classes()
    ]
    return _json(classes)


@tool
async def webquik_search_securities(
    query: str,
    ctx: Context,
    class_code: str | None = None,
    limit: int = 30,
) -> str:
    """Search securities by ticker or name within loaded class lists."""
    client = await _client_for(ctx)
    _require_auth(client)
    return _json(client.search_securities(query, class_code=class_code, limit=limit))


@tool
async def webquik_get_portfolio(ctx: Context) -> str:
    """Subscribe to and return client portfolio positions."""
    client = await _client_for(ctx)
    _require_auth(client)
    return _json(_table("portfolio", *await client.book_portfolio()))


@tool
async def webquik_get_orders(
    ctx: Context,
    include_stop_orders: bool = True,
) -> str:
    """Subscribe to and return active orders."""
    client = await _client_for(ctx)
    _require_auth(client)
    result = {"orders": _table("orders", *await client.book_orders())}
    if include_stop_orders:
        result["stop_orders"] = _table("stop_orders", *await client.book_stop_orders())
    return _json(result)


@tool
async def webquik_get_trades(ctx: Context) -> str:
    """Subscribe to and return recent trades."""
    client = await _client_for(ctx)
    _require_auth(client)
    return _json(_table("trades", *await client.book_trades()))


@tool
async def webquik_get_limits(ctx: Context) -> str:
    """Return cash and depo limits."""
    client = await _client_for(ctx)
    _require_auth(client)
    return _json(_table("limits", *await client.book_limits()))


@tool
async def webquik_get_quotes(
    class_code: str,
    sec_code: str,
    ctx: Context,
    depth: int = 10,
) -> str:
    """Get order book quotes for an instrument (e.g. class_code=TQBR, sec_code=SBER)."""
    client = await _client_for(ctx)
    _require_auth(client)
    quotes = await client.get_quotes(class_code, sec_code, depth=depth)
    return _json(quotes)


@tool
async def webquik_get_security_info(
    class_code: str,
    sec_code: str,
    ctx: Context,
) -> str:
    """Get static parameters for a security (lot size, price step, etc.)."""
    client = await _client_for(ctx)
    _require_auth(client)
    info = await client.get_security_info(class_code, sec_code)
    return _json(info)


@tool
async def webquik_send_order(
    class_code: str,
    sec_code: str,
    account: str,
    client_code: str,
    side: Literal["buy", "sell"],
    quantity: Annotated[int, Field(gt=0, description="Whole number of LOTS, not shares")],
    ctx: Context,
    order_type: Literal["limit", "market"] = "limit",
    price: Annotated[float | None, Field(gt=0, allow_inf_nan=False)] = None,
) -> str:
    """Place a new order on MOEX via webQUIK. This spends real money.

    Confirm instrument, side, quantity and price with the user first.
    side: buy | sell
    order_type: limit (price is required) | market
    account: trading account (e.g. L01-00000F00)
    client_code: broker client code

    status=reply_received means the server answered: read the reply, it can be a
    rejection. status=unknown means the order may have been placed: never resend
    it, check webquik_get_orders and webquik_get_trades first.
    """
    client = await _client_for(ctx)
    _require_auth(client)
    if order_type == "limit" and price is None:
        raise ToolError("Для лимитной заявки нужна цена (price)")
    limit = _max_order_lots()
    if limit and quantity > limit:
        raise ToolError(f"{quantity} лотов больше ограничения MAX_ORDER_LOTS={limit}")
    result = await client.send_order(
        class_code=class_code,
        sec_code=sec_code,
        account=account,
        client_code=client_code,
        quantity=quantity,
        sell=side == "sell",
        is_market=order_type == "market",
        price=price if order_type == "limit" else 0.0,
    )
    return _json(result)


@tool
async def webquik_cancel_order(
    order_number: str,
    class_code: str,
    ctx: Context,
) -> str:
    """Cancel an active order by order number and class code."""
    client = await _client_for(ctx)
    _require_auth(client)
    result = await client.cancel_order(order_number, class_code)
    return _json(result)


register_claude_download_routes(mcp)


@mcp.custom_route("/health", methods=["GET"])
async def health_check(_request: Request) -> Response:
    return JSONResponse({"status": "ok"})


@mcp.custom_route("/ready", methods=["GET"])
async def ready_check(_request: Request) -> Response:
    return JSONResponse({"status": "ready"})


def main() -> None:
    _max_order_lots()  # опечатка в настройке должна быть видна сразу
    if _is_http():
        if mcp.settings.auth is None:
            raise SystemExit(
                "Сервер не запущен: по HTTP нужны токены пользователей.\n"
                "Задайте MCP_AUTH_TOKENS=имя:токен,имя2:токен2\n"
                'Создать токен: python -c "import secrets; print(secrets.token_urlsafe(48))"'
            )
        host = os.environ.get("MCP_HOST", "127.0.0.1")
        port = int(os.environ.get("MCP_PORT", "3001"))
        mcp.run(transport="streamable-http", host=host, port=port, stateless_http=False)
    else:
        mcp.run()


if __name__ == "__main__":
    main()
