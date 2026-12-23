"""Мост к QUIK: доступ, цены, заявки, сделки, позиции."""

import json
import threading
import time
from contextlib import contextmanager

import bridge
import pytest
import simple_websocket
from fakes import FakeQuik
from quik_python import Quik
from werkzeug.serving import make_server

TOKEN = "t" * 48
ORIGIN = "http://localhost:5173"
HEADERS = {"X-Bridge-Token": TOKEN, "Origin": ORIGIN}
ORDER = {"action": "buy", "type": "limit", "ticker": "SBER", "quantity": 1, "price": 300.5}
DATE = {"year": 2026, "month": 12, "day": 22, "hour": 10, "min": 5, "sec": 0, "ms": 0}


@pytest.fixture(scope="module")
def quik():
    fake = FakeQuik()
    # Порт настоящего QUIK (34130) в тестах не используется никогда
    bridge.Quik = lambda host: Quik(port=fake.port, host="127.0.0.1")
    threading.Thread(target=bridge.start_quik_connection, daemon=True).start()
    wait_ready()
    return fake


def wait_ready():
    deadline = time.time() + 20
    while not bridge.quik_holder["ready"]:
        assert time.time() < deadline, "мост не подключился к имитации QUIK"
        time.sleep(0.05)


@pytest.fixture
def web(quik, monkeypatch):
    quik.delay, quik.reject, quik.answer_transactions = 0.0, None, True
    quik.transactions.clear()
    monkeypatch.setattr(bridge, "BRIDGE_TOKEN", TOKEN)
    monkeypatch.setattr(bridge, "FRONTEND_ORIGINS", [ORIGIN])
    monkeypatch.setattr(bridge, "QUIK_ACCOUNT", "ACC")
    monkeypatch.setattr(bridge, "QUIK_CLIENT_CODE", "CLIENT")
    monkeypatch.setattr(bridge, "QUIK_CLASSCODE", "TQBR")
    monkeypatch.setattr(bridge, "MAX_ORDER_LOTS", 0)
    wait_ready()
    return bridge.app.test_client()


def test_access(web):
    assert web.get("/quotes?symbols=SBER", headers=HEADERS).status_code == 200
    assert web.get("/quotes?symbols=SBER").status_code == 401
    assert web.get("/quotes?symbols=SBER", headers={**HEADERS, "X-Bridge-Token": "x"}).status_code == 401
    for origin in ("https://evil.example", "null", "http://127.0.0.1:5173"):
        response = web.post("/trade", json=ORDER, headers={**HEADERS, "Origin": origin})
        assert response.status_code == 403


def test_history_time_and_intervals(web):
    day = web.get("/history?symbol=SBER&interval=24", headers=HEADERS).json
    assert day[1]["time"] == 1797897600000  # 22.12.2026 00:00 UTC
    minute = web.get("/history?symbol=SBER&interval=30", headers=HEADERS).json
    assert minute[1]["time"] == 1797923100000  # 22.12.2026 10:05 по Москве
    assert web.get("/history?symbol=SBER&interval=45", headers=HEADERS).status_code == 400


def test_thirty_minutes_are_not_replaced_with_days():
    assert bridge.parse_interval("30") is bridge.CandleInterval.M30


def test_bad_or_unknown_ticker(web):
    for ticker in ("SBER|1|x", 'SB"ER', ""):
        assert web.get("/history", query_string={"symbol": ticker}, headers=HEADERS).status_code == 400
    assert web.get("/history?symbol=NOPE", headers=HEADERS).status_code == 404


def test_abandoned_request_does_not_shift_prices(web, quik, monkeypatch):
    """Раньше после таймаута GAZP показывал цену SBER."""
    assert web.get("/quotes?symbols=SBER,GAZP", headers=HEADERS).status_code == 200
    run = bridge.run_on_quik
    monkeypatch.setattr(bridge, "run_on_quik", lambda func, timeout: run(func, 0.2))
    quik.delay = 0.5
    assert web.get("/quotes?symbols=SBER", headers=HEADERS).status_code == 504
    monkeypatch.setattr(bridge, "run_on_quik", run)
    quik.delay = 0.0
    for _ in range(5):
        quotes = web.get("/quotes?symbols=GAZP,SBER", headers=HEADERS).json
        assert {q["symbol"]: q["last"] for q in quotes} == {"GAZP": 125.0, "SBER": 300.0}


def test_order_reaches_quik(web, quik):
    response = web.post("/trade", json=ORDER, headers=HEADERS)
    assert response.status_code == 200, response.json
    sent = quik.transactions[0]
    expected = {
        "ACTION": "NEW_ORDER", "CLASSCODE": "TQBR", "SECCODE": "SBER", "OPERATION": "B", "TYPE": "L",
        "QUANTITY": "1", "PRICE": "300.5", "ACCOUNT": "ACC", "CLIENT_CODE": "CLIENT",
    }
    assert {key: str(sent[key]) for key in expected} == expected
    assert str(sent["TRANS_ID"]) == response.json["transId"]

    order = {**ORDER, "action": "sell", "type": "market", "price": None, "quantity": 7}
    assert web.post("/trade", json=order, headers=HEADERS).status_code == 200
    sent = quik.transactions[1]
    assert [str(sent[k]) for k in ("OPERATION", "TYPE", "QUANTITY", "PRICE")] == ["S", "M", "7", "0"]


@pytest.mark.parametrize(
    "bad",
    [
        {"action": "продать"}, {"action": None}, {"type": "stop"}, {"type": None}, {"ticker": "SB|ER"},
        {"quantity": 0}, {"quantity": -1}, {"quantity": 1.5}, {"quantity": True}, {"quantity": "NaN"},
        {"quantity": None}, {"quantity": 1000}, {"price": 0}, {"price": "NaN"}, {"price": "Infinity"},
        {"price": None}, {"stopLoss": 290}, {"takeProfit": 310},
    ],
)
def test_bad_order_is_never_sent(web, quik, monkeypatch, bad):
    monkeypatch.setattr(bridge, "MAX_ORDER_LOTS", 100)
    response = web.post("/trade", json={**ORDER, **bad}, headers=HEADERS)
    assert response.status_code == 400 and response.json["status"] == "error"
    assert quik.transactions == []


def test_not_an_object(web, quik):
    for body in ([], "x", None):
        assert web.post("/trade", json=body, headers=HEADERS).status_code == 400
    assert quik.transactions == []


def test_rejected_order_is_an_error(web, quik):
    quik.reject = "Не хватает денег"
    response = web.post("/trade", json=ORDER, headers=HEADERS)
    assert response.status_code == 422
    assert "Не хватает денег" in response.json["message"]


def test_unanswered_order_is_unknown_and_sent_once(web, quik, monkeypatch):
    run = bridge.run_on_quik
    monkeypatch.setattr(bridge, "run_on_quik", lambda func, timeout: run(func, 0.5))
    quik.answer_transactions = False
    response = web.post("/trade", json=ORDER, headers=HEADERS)
    assert response.json["status"] == "unknown"
    assert "повторно" in response.json["message"]
    assert len(quik.transactions) == 1


def test_fills(web, quik):
    row = {"sec_code": "SBER", "class_code": "TQBR", "price": 300.0, "qty": 2, "datetime": DATE}
    quik.trades = [
        {**row, "trade_num": 1, "order_num": 10, "flags": 0, "account": "ACC", "client_code": "CLIENT"},
        {**row, "trade_num": 2, "order_num": 11, "flags": 4, "account": "ACC", "client_code": "CLIENT"},
        {**row, "trade_num": 3, "order_num": 12, "flags": 4, "account": "OTHER", "client_code": "X"},
    ]
    fills = web.get("/fills?symbol=SBER", headers=HEADERS).json
    assert [(f["id"], f["side"], f["quantity"]) for f in fills] == [("1", "buy", 2), ("2", "sell", 2)]
    assert fills[0]["time"] == 1797923100000


def test_positions(web, quik):
    row = {"sec_code": "SBER", "trdaccid": "ACC", "client_code": "CLIENT", "wa_position_price": 290.0}
    quik.depo_limits = [
        {**row, "limit_kind": 0, "currentbal": 100},
        {**row, "limit_kind": 2, "currentbal": 50},  # с учётом сегодняшней продажи 50 акций
        {**row, "limit_kind": 2, "currentbal": 999, "client_code": "OTHER"},
    ]
    (position,) = web.get("/positions?symbol=SBER", headers=HEADERS).json
    assert (position["side"], position["quantity"], position["shares"]) == ("buy", 5, 50)
    assert position["entryPrice"] == 290.0
    quik.depo_limits = []
    assert web.get("/positions?symbol=SBER", headers=HEADERS).json == []


def test_no_connection_is_an_error_not_empty_data(web, monkeypatch):
    monkeypatch.setitem(bridge.quik_holder, "ready", False)
    for path in ("/history?symbol=SBER", "/quotes?symbols=SBER", "/fills", "/positions"):
        assert web.get(path, headers=HEADERS).status_code == 503


@contextmanager
def open_socket():
    server = make_server("127.0.0.1", 0, bridge.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield simple_websocket.Client(
            f"ws://127.0.0.1:{server.server_port}/ws?token={TOKEN}", headers={"Origin": ORIGIN}
        )
    finally:
        server.shutdown()


def test_websocket_switches_symbols(web, quik):
    with open_socket() as ws:
        for symbol, price in (("SBER", 300.0), ("GAZP", 125.0)):
            ws.send(json.dumps({"type": "subscribe", "symbol": symbol, "interval": "5"}))
            message = json.loads(ws.receive(timeout=10))
            assert (message["type"], message["symbol"], message["data"]["close"]) == ("bar", symbol, price)
        ws.send(json.dumps({"type": "subscribe", "symbol": "SB|ER"}))
        assert json.loads(ws.receive(timeout=10))["type"] == "error"
        ws.close()
        # Закрытая вкладка не должна сдвигать ответы следующим запросам
        for _ in range(5):
            assert web.get("/quotes?symbols=GAZP", headers=HEADERS).json[0]["last"] == 125.0


def test_finished_candle_gets_its_final_price(web, quik, monkeypatch):
    monkeypatch.setitem(quik.prices, "SBER", 300.0)
    monkeypatch.setattr(quik, "first_day", 21)
    with open_socket() as ws:
        ws.send(json.dumps({"type": "subscribe", "symbol": "SBER", "interval": "5"}))
        forming = json.loads(ws.receive(timeout=10))
        # Между опросами цена изменилась и началась новая свеча
        quik.prices["SBER"], quik.first_day = 305.0, 22
        final, following = (json.loads(ws.receive(timeout=10)) for _ in range(2))
        ws.close()
    assert (forming["closed"], forming["data"]["close"]) == (False, 300.0)
    assert final["closed"] and final["data"]["time"] == forming["data"]["time"]
    assert final["data"]["close"] == 305.0
    assert not following["closed"] and following["data"]["time"] > final["data"]["time"]
