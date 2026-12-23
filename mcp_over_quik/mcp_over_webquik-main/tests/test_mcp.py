"""MCP-сервер webQUIK: стаканы, заявки, вход, разделение пользователей."""

import asyncio
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import httpx2 as httpx
import pytest
from fakes import FakeWebQuik
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_over_quik.auth import parse_tokens
from mcp_over_quik.client import ConnectionState, WebQuikClient, WebQuikError
from mcp_over_quik.sessions import SessionStore

from mcp_over_quik import client as client_module
from mcp_over_quik import server

pytestmark = pytest.mark.anyio

ORDER = {"class_code": "TQBR", "sec_code": "SBER", "account": "A", "client_code": "C"}


@pytest.fixture
async def webquik(monkeypatch):
    for name in ("MCP_TRANSPORT", "WEBQUIK_LOGIN", "WEBQUIK_PASSWORD", "MAX_ORDER_LOTS"):
        monkeypatch.delenv(name, raising=False)
    async with FakeWebQuik() as fake:
        monkeypatch.setattr(
            WebQuikClient, "ws_url", property(lambda _self: f"ws://127.0.0.1:{fake.port}/quik")
        )
        monkeypatch.setattr(client_module, "build_ssl_context", lambda: None)
        yield fake


async def logged_in() -> WebQuikClient:
    client = WebQuikClient()
    await client.login("4001", "secret")
    return client


def text(result) -> str:
    return result.content[0].text


async def call(mcp_client, name, **arguments):
    return await mcp_client.call_tool(name, arguments)


async def test_quotes_belong_to_requested_security(webquik):
    client = await logged_in()
    assert await client.get_quotes("TQBR", "SBER") == {"TQBR|SBER": {"bid": 300.0}}
    # Поток по SBER продолжается, но по запросу GAZP должен прийти GAZP
    for _ in range(5):
        assert await client.get_quotes("TQBR", "GAZP") == {"TQBR|GAZP": {"bid": 125.0}}
    await client.disconnect()


async def test_parallel_orders_get_their_own_replies(webquik):
    client = await logged_in()
    webquik.order_delay = 0.05
    common = {"class_code": "TQBR", "account": "A", "client_code": "C", "quantity": 1, "price": 1.0}
    replies = await asyncio.gather(
        client.send_order(sec_code="SBER", **common), client.send_order(sec_code="GAZP", **common)
    )
    assert [r["status"] for r in replies] == ["reply_received"] * 2
    assert "SBER" in json.dumps(replies[0]) and "GAZP" in json.dumps(replies[1])
    await client.disconnect()


async def test_late_reply_is_not_passed_off_as_next_one(webquik, monkeypatch):
    monkeypatch.setattr(WebQuikClient, "_TRADE_TIMEOUT_SEC", 0.1)
    monkeypatch.setattr(WebQuikClient, "_LATE_REPLY_SEC", 0.5)
    client = await logged_in()
    common = {"class_code": "TQBR", "account": "A", "client_code": "C", "quantity": 1, "price": 1.0}
    webquik.order_delay = 0.3
    first = await client.send_order(sec_code="SBER", **common)
    webquik.order_delay = 0.0
    second = await client.send_order(sec_code="GAZP", **common)
    third = await client.send_order(sec_code="GAZP", **common)
    assert [first["status"], second["status"]] == ["unknown", "unknown"]
    assert len(second["unmatched_replies"]) == 2
    assert third["status"] == "reply_received" and "GAZP" in json.dumps(third)
    await client.disconnect()


async def test_no_reply_is_reported_as_unknown(webquik, monkeypatch):
    monkeypatch.setattr(WebQuikClient, "_TRADE_TIMEOUT_SEC", 0.1)
    monkeypatch.setattr(WebQuikClient, "_LATE_REPLY_SEC", 0.1)
    webquik.order_reply = False
    client = await logged_in()
    result = await client.send_order(
        class_code="TQBR", sec_code="SBER", account="A", client_code="C", quantity=1, price=1.0
    )
    assert result["status"] == "unknown"
    assert len(webquik.orders) == 1
    await client.disconnect()


@pytest.mark.parametrize("frame", ["[1,2]", '{"msgid":"abc"}', '{"msgid":21000,"classList":[null]}', "not json"])
async def test_unexpected_frame_does_not_close_session(webquik, frame):
    client = await logged_in()
    await webquik.connections[-1].send(frame)
    await asyncio.sleep(0.05)
    assert client.session.state == ConnectionState.AUTHENTICATED
    assert await client.get_quotes("TQBR", "SBER")
    await client.disconnect()


async def test_lost_connection_during_order_is_unknown(webquik):
    webquik.order_reply = False
    client = await logged_in()
    asyncio.get_running_loop().call_later(0.1, asyncio.ensure_future, webquik.connections[-1].close())
    result = await asyncio.wait_for(
        client.send_order(
            class_code="TQBR", sec_code="SBER", account="A", client_code="C", quantity=1, price=1.0
        ),
        timeout=5,
    )
    assert result["status"] == "unknown"
    with pytest.raises(WebQuikError):
        await client.get_quotes("TQBR", "SBER")


async def test_single_order_rows_are_merged(webquik):
    client = await logged_in()
    for number in (1, 2, 3):
        await webquik.connections[-1].send(json.dumps({"msgid": 21001, "number": number, "scode": "SBER"}))
    await asyncio.sleep(0.05)
    assert [row["number"] for row in client.session.orders] == [1, 2, 3]
    await client.disconnect()


@pytest.mark.parametrize(
    "bad",
    [
        {"side": "продать"},
        {"side": "sell "},
        {"side": None},
        {"order_type": "MKT"},
        {"order_type": "рыночная"},
        {"quantity": 0},
        {"quantity": -5},
        {"quantity": 1.5},
        {"price": 0},
        {"price": -3},
        {"price": None},
        {"price": "NaN"},
    ],
)
async def test_bad_order_is_never_sent(webquik, bad):
    async with Client(server.mcp) as mcp_client:
        await call(mcp_client, "login", login="4001", password="secret")
        arguments = {**ORDER, "side": "sell", "quantity": 1, "price": 300.0, **bad}
        result = await call(mcp_client, "webquik_send_order", **arguments)
        assert result.is_error
        assert webquik.orders == []


async def test_valid_orders(webquik, monkeypatch):
    async with Client(server.mcp) as mcp_client:
        await call(mcp_client, "login", login="4001", password="secret")
        await call(mcp_client, "webquik_send_order", **ORDER, side="sell", quantity=2, price=0.00001)
        await call(mcp_client, "webquik_send_order", **ORDER, side="buy", quantity=3, order_type="market")
        fields = [(o["sell"], o["isMarket"], o["quantity"], o["price"]) for o in webquik.orders]
        assert fields[0] == (1, 0, 2, "0.00001")
        assert fields[1][:3] == (0, 1, 3)

        monkeypatch.setenv("MAX_ORDER_LOTS", "5")
        result = await call(mcp_client, "webquik_send_order", **ORDER, side="buy", quantity=6, price=1.0)
        assert result.is_error and "MAX_ORDER_LOTS" in text(result)
        assert len(webquik.orders) == 2


async def test_login_from_settings_and_no_session_key(webquik, monkeypatch):
    async with Client(server.mcp) as mcp_client:
        result = await call(mcp_client, "webquik_get_portfolio")
        assert result.is_error and "login" in text(result)
        result = await call(mcp_client, "login")
        assert result.is_error and "WEBQUIK_LOGIN" in text(result)
        result = await call(mcp_client, "login", login="4001", password="bad")
        assert result.is_error and "Неверный пароль" in text(result)

        monkeypatch.setenv("WEBQUIK_LOGIN", "4777")
        monkeypatch.setenv("WEBQUIK_PASSWORD", "secret")
        result = await call(mcp_client, "login")
        assert json.loads(text(result))["trading_accounts"] == ["4777"]
        for name in ("session_status", "logout"):
            assert "session_key" not in text(await call(mcp_client, name))


async def test_missing_table_is_not_called_empty(webquik):
    async with Client(server.mcp) as mcp_client:
        await call(mcp_client, "login", login="4001", password="secret")
        portfolio = json.loads(text(await call(mcp_client, "webquik_get_portfolio")))
        assert portfolio == {"portfolio": [{"owner": "4001"}]}
        trades = json.loads(text(await call(mcp_client, "webquik_get_trades")))
        assert trades["trades"] == [] and "не подтверждено" in trades["warning"]


async def test_idle_sessions_are_closed(webquik):
    async with SessionStore(idle_timeout_sec=0) as store:
        client = await store.replace("user", "ignored")
        await client.login("4001", "secret")
        await asyncio.sleep(0.01)
        await store.close_idle()
        assert await store.get("user") is None
        assert client.session.state == ConnectionState.DISCONNECTED


def test_token_settings():
    assert parse_tokens(f"ivan:{'a' * 32}, olga:{'b' * 32}") == {"ivan": "a" * 32, "olga": "b" * 32}
    for bad in ("ivan", "ivan:short", f"ivan:{'a' * 32},olga:{'a' * 32}", f":{'a' * 32}"):
        with pytest.raises(ValueError):
            parse_tokens(bad)


@pytest.fixture
async def http_url(webquik):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {
        **os.environ,
        "FAKE_WEBQUIK_URL": f"ws://127.0.0.1:{webquik.port}/quik",
        "MCP_TRANSPORT": "streamable-http",
        "MCP_HOST": "127.0.0.1",
        "MCP_PORT": str(port),
        "MCP_AUTH_TOKENS": f"ivan:{'a' * 32},olga:{'b' * 32}",
        "WEBQUIK_LOGIN": "4SERVER",
        "WEBQUIK_PASSWORD": "secret",
    }
    process = subprocess.Popen([sys.executable, Path(__file__).with_name("http_server.py")], env=env)
    url = f"http://127.0.0.1:{port}"
    try:
        async with httpx.AsyncClient() as http:
            for _ in range(100):
                try:
                    if (await http.get(f"{url}/health")).status_code == 200:
                        break
                except httpx.TransportError:
                    await asyncio.sleep(0.1)
        yield url
    finally:
        process.terminate()
        await asyncio.to_thread(process.wait, 15)  # в потоке: имитация webQUIK должна отвечать
    if sys.platform != "win32":  # в Windows terminate() обрывает процесс, и выйти он не успевает
        assert webquik.logouts == len(webquik.connections), "при остановке сервер должен закрыть все входы"


def http_client(url, token, mode):
    http = httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=30)
    return Client(streamable_http_client(f"{url}/mcp", http_client=http), mode=mode)


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_http_users_are_separated(http_url, mode):
    async with http_client(http_url, "a" * 32, mode) as ivan, http_client(http_url, "b" * 32, mode) as olga:
        await call(ivan, "login", login="4IVAN", password="secret")
        result = await call(olga, "webquik_get_portfolio")
        assert result.is_error, "без своего входа чужой портфель виден не должен быть"
        result = await call(olga, "login")
        assert result.is_error, "счёт из настроек сервера не должен доставаться пользователям"

        await call(olga, "login", login="4OLGA", password="secret")
        assert "4IVAN" in text(await call(ivan, "webquik_get_portfolio"))
        assert "4OLGA" in text(await call(olga, "webquik_get_portfolio"))


async def test_http_requires_token(http_url):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    headers = {"Accept": "application/json, text/event-stream"}
    async with httpx.AsyncClient() as http:
        for extra in ({}, {"Authorization": "Bearer wrong"}):
            response = await http.post(f"{http_url}/mcp", json=body, headers={**headers, **extra})
            assert response.status_code == 401
        config = (await http.get(f"{http_url}/claude/mcp.json")).json()
        assert config["mcpServers"]["webquik"]["url"] == "http://localhost:3001/mcp"
