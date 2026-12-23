import asyncio
import datetime
import inspect
import json
import os
import queue
import threading
import time
from types import SimpleNamespace

from flask import Flask, jsonify, request
from flask_cors import CORS
from flask_sock import Sock
from quik_python import Quik
from quik_python.data_structures import CandleInterval

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

QUIK_HOST = os.getenv("QUIK_HOST", "localhost")
QUIK_CLASSCODE = os.getenv("QUIK_CLASSCODE", "TQBR")
QUIK_ACCOUNT = os.getenv("QUIK_ACCOUNT", "").strip()
QUIK_CLIENT_CODE = os.getenv("QUIK_CLIENT_CODE", "").strip()

# Москва круглый год UTC+3 (не требует пакета tzdata на Windows)
MSK_TZ = datetime.timezone(datetime.timedelta(hours=3))
UTC_TZ = datetime.timezone.utc

DAILY_OR_HIGHER = {"24", "7", "31", "1M"}

app = Flask(__name__)
CORS(app)
sock = Sock(app)

quik_holder = {
    "quik": None,
    "ready": False,
    "loop": None,
}
loop_ready_event = threading.Event()

_trans_id_lock = threading.Lock()
_last_trans_id = int(time.time() * 100) % 2_000_000_000


def next_trans_id() -> str:
    global _last_trans_id
    with _trans_id_lock:
        _last_trans_id += 1
        if _last_trans_id >= 2_147_483_647:
            _last_trans_id = 1
        return str(_last_trans_id)


def parse_quik_time(quik_time_str, daily_or_higher: bool = False) -> int:
    time_str = str(quik_time_str).strip()
    dt = None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y%m%d%H%M%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            dt = datetime.datetime.strptime(time_str, fmt)
            break
        except ValueError:
            continue

    if dt is None:
        return int(datetime.datetime.now(UTC_TZ).timestamp() * 1000)

    if daily_or_higher:
        # По документации TradeCanvas дневные/недельные/месячные свечи в 00:00 UTC
        dt = datetime.datetime(dt.year, dt.month, dt.day, tzinfo=UTC_TZ)
    else:
        dt = dt.replace(tzinfo=MSK_TZ)

    return int(dt.timestamp() * 1000)


def get_quik_interval(interval_str: str):
    if interval_str in ("31", "1M"):
        for name in ("MN1", "MN", "M", "MONTH"):
            member = getattr(CandleInterval, name, None)
            if member is not None:
                return member
        try:
            return CandleInterval(23200)
        except ValueError:
            return SimpleNamespace(value=23200)

    mapping = {
        "1": CandleInterval.M1,
        "5": CandleInterval.M5,
        "10": CandleInterval.M10,
        "15": CandleInterval.M15,
        "60": CandleInterval.H1,
        "240": CandleInterval.H4,
        "24": CandleInterval.D1,
        "7": CandleInterval.W1,
    }
    return mapping.get(interval_str, CandleInterval.D1)


async def check_alive(quik) -> bool:
    res = quik.is_service_alive()
    if inspect.isawaitable(res):
        return bool(await res)
    return bool(res)


def start_quik_connection():
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    quik_holder["loop"] = loop
    loop_ready_event.set()

    async def _connect_forever():
        while True:
            quik = None
            try:
                print(f"Подключение к QUIK ({QUIK_HOST})...")
                quik = Quik(host=QUIK_HOST)
                await quik.initialize()
                if not await check_alive(quik):
                    raise RuntimeError("QUIK не отвечает на is_service_alive()")

                quik_holder["quik"] = quik
                quik_holder["ready"] = True
                print("Подключение к QUIK успешно!")

                while True:
                    await asyncio.sleep(5)
                    if not await check_alive(quik):
                        raise RuntimeError("Потеряна связь с QUIK")
            except Exception as e:
                print(f"Ошибка QUIK: {e}. Повтор через 5 сек...")
            finally:
                quik_holder["ready"] = False
                quik_holder["quik"] = None
                if quik is not None:
                    close_fn = getattr(quik, "close", None) or getattr(quik, "stop_service", None)
                    if callable(close_fn):
                        try:
                            res = close_fn()
                            if inspect.isawaitable(res):
                                await res
                        except Exception:
                            pass
            await asyncio.sleep(5)

    loop.run_until_complete(_connect_forever())


def serialize_bar(b, daily_or_higher: bool = False) -> dict:
    return {
        "time": parse_quik_time(b.datetime, daily_or_higher=daily_or_higher),
        "open": float(b.open),
        "high": float(b.high),
        "low": float(b.low),
        "close": float(b.close),
        "volume": float(b.volume),
    }


@app.route("/login", methods=["POST"])
def login():
    if quik_holder["ready"]:
        return jsonify({"status": "success", "message": "Подключено к QUIK"})
    return jsonify({"status": "error", "message": "Нет соединения с QUIK"}), 503


@app.route("/history", methods=["GET"])
def get_history():
    symbol = request.args.get("symbol", "SBER").strip().upper()
    interval_str = request.args.get("interval", "24").strip()
    try:
        count = max(1, min(int(request.args.get("count", "500")), 5000))
    except ValueError:
        count = 500

    if not quik_holder["ready"] or not quik_holder["quik"]:
        return jsonify({"error": "QUIK не подключен"}), 503

    loop = quik_holder["loop"]
    quik = quik_holder["quik"]
    candle_interval = get_quik_interval(interval_str)
    daily_or_higher = interval_str in DAILY_OR_HIGHER

    async def _get_bars():
        bars = await quik.candles.get_last_candles(QUIK_CLASSCODE, symbol, candle_interval, count)
        if not bars:
            return []
        return [serialize_bar(b, daily_or_higher=daily_or_higher) for b in bars]

    try:
        future = asyncio.run_coroutine_threadsafe(_get_bars(), loop)
        return jsonify(future.result(timeout=15))
    except Exception as e:
        print(f"Ошибка истории {symbol} ({interval_str}): {e}")
        return jsonify([])


@app.route("/quotes", methods=["GET"])
def get_quotes():
    symbols_str = request.args.get("symbols", "")
    symbols = list(dict.fromkeys(s.strip().upper() for s in symbols_str.split(",") if s.strip()))
    if not symbols:
        return jsonify([])

    if not quik_holder["ready"] or not quik_holder["quik"]:
        return jsonify([{"symbol": sym, "last": 0, "prevClose": 0} for sym in symbols])

    loop = quik_holder["loop"]
    quik = quik_holder["quik"]

    async def _fetch_one(sym: str):
        try:
            bars = await quik.candles.get_last_candles(QUIK_CLASSCODE, sym, CandleInterval.D1, 2)
            last_price = 0.0
            prev_close = 0.0
            if bars and len(bars) >= 2:
                last_price = float(bars[-1].close)
                prev_close = float(bars[-2].close)
            elif bars and len(bars) == 1:
                last_price = float(bars[-1].close)
                prev_close = last_price
            return {"symbol": sym, "last": last_price, "prevClose": prev_close}
        except Exception as e:
            print(f"Ошибка котировки для {sym}: {e}")
            return {"symbol": sym, "last": 0, "prevClose": 0}

    async def _get_quotes():
        return await asyncio.gather(*(_fetch_one(sym) for sym in symbols))

    try:
        future = asyncio.run_coroutine_threadsafe(_get_quotes(), loop)
        return jsonify(future.result(timeout=10))
    except Exception as e:
        print(f"Таймаут котировок: {e}")
        return jsonify([{"symbol": sym, "last": 0, "prevClose": 0} for sym in symbols])


@app.route("/trade", methods=["POST"])
def trade():
    if not QUIK_ACCOUNT:
        return jsonify({"status": "error", "message": "Не задан QUIK_ACCOUNT в .env"}), 500
    if not quik_holder["ready"] or not quik_holder["quik"]:
        return jsonify({"status": "error", "message": "QUIK не подключен"}), 503

    data = request.get_json(silent=True) or {}
    action = str(data.get("action", "")).lower()
    ticker = str(data.get("ticker", "")).strip().upper()
    order_type = str(data.get("type", "market")).lower()
    raw_qty = data.get("quantity")
    raw_price = data.get("price", 0)
    stop_loss = data.get("stopLoss")
    take_profit = data.get("takeProfit")

    if action not in ("buy", "sell"):
        return jsonify({"status": "error", "message": f"Некорректное направление: {action!r}"}), 400
    if not ticker:
        return jsonify({"status": "error", "message": "Не указан тикер"}), 400
    try:
        qty = int(raw_qty)
        if qty <= 0:
            raise ValueError
    except (TypeError, ValueError):
        return jsonify({"status": "error", "message": f"Некорректное количество (лоты): {raw_qty!r}"}), 400

    if order_type not in ("market", "limit"):
        return jsonify({"status": "error", "message": f"Тип ордера {order_type!r} не поддерживается"}), 400

    price = 0.0
    if order_type == "limit":
        try:
            price = float(raw_price)
            if price <= 0:
                raise ValueError
        except (TypeError, ValueError):
            return jsonify({"status": "error", "message": f"Некорректная цена: {raw_price!r}"}), 400

    trans = {
        "TRANS_ID": next_trans_id(),
        "ACTION": "NEW_ORDER",
        "CLASSCODE": QUIK_CLASSCODE,
        "SECCODE": ticker,
        "OPERATION": "B" if action == "buy" else "S",
        "QUANTITY": str(qty),
        "ACCOUNT": QUIK_ACCOUNT,
        "TYPE": "L" if order_type == "limit" else "M",
        "PRICE": str(price) if order_type == "limit" else "0",
    }
    if QUIK_CLIENT_CODE:
        trans["CLIENT_CODE"] = QUIK_CLIENT_CODE

    loop = quik_holder["loop"]
    quik = quik_holder["quik"]

    async def _send():
        return await quik.send_transaction(trans)

    try:
        future = asyncio.run_coroutine_threadsafe(_send(), loop)
        res = future.result(timeout=10)
        response = {"status": "success", "transId": trans["TRANS_ID"], "details": res}
        if stop_loss is not None or take_profit is not None:
            response["warning"] = "SL/TP пока не поддерживаются в NEW_ORDER и не были выставлены."
        return jsonify(response)
    except Exception as e:
        print(f"Ошибка отправки заявки {trans}: {e}")
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route("/fills", methods=["GET"])
def get_fills():
    symbol = request.args.get("symbol", "SBER").strip().upper()
    if not quik_holder["ready"] or not quik_holder["quik"]:
        return jsonify([])

    loop = quik_holder["loop"]
    quik = quik_holder["quik"]

    async def _get_fills():
        raw_fills = []
        if hasattr(quik, "trades") and hasattr(quik.trades, "get_fills"):
            raw_fills = await quik.trades.get_fills(QUIK_CLASSCODE, symbol)
        elif hasattr(quik, "orders") and hasattr(quik.orders, "get_fills"):
            raw_fills = await quik.orders.get_fills(QUIK_CLASSCODE, symbol)

        fills = []
        for idx, f in enumerate(raw_fills or []):
            order_id = str(getattr(f, "order_num", "0"))
            trade_id = str(getattr(f, "trade_num", f"{order_id}-{idx}"))
            fills.append({
                "id": trade_id,
                "orderId": order_id,
                "symbol": getattr(f, "sec_code", symbol) or symbol,
                "side": "buy" if getattr(f, "side", "B") == "B" else "sell",
                "price": float(getattr(f, "price", 0)),
                "quantity": int(getattr(f, "quantity", 0)),
                "time": parse_quik_time(getattr(f, "datetime", ""), daily_or_higher=False),
            })
        return fills

    try:
        future = asyncio.run_coroutine_threadsafe(_get_fills(), loop)
        return jsonify(future.result(timeout=10))
    except Exception as e:
        print(f"Ошибка получения сделок {symbol}: {e}")
        return jsonify([])


@app.route("/positions", methods=["GET"])
def get_positions():
    symbol = request.args.get("symbol", "SBER").strip().upper()
    if not quik_holder["ready"] or not quik_holder["quik"]:
        return jsonify([])

    loop = quik_holder["loop"]
    quik = quik_holder["quik"]

    async def _get_positions():
        raw_pos = []
        if hasattr(quik, "positions"):
            if hasattr(quik.positions, "get_positions"):
                raw_pos = await quik.positions.get_positions()
            elif hasattr(quik.positions, "get_open_positions"):
                raw_pos = await quik.positions.get_open_positions()

        positions = []
        for p in raw_pos or []:
            sec_code = getattr(p, "sec_code", None)
            if sec_code != symbol:
                continue
            qty = float(getattr(p, "quantity", 0))
            if qty == 0:
                continue
            positions.append({
                "id": f"pos-{symbol}",
                "symbol": symbol,
                "side": "buy" if qty > 0 else "sell",
                "entryPrice": float(getattr(p, "price", 0)),
                "quantity": abs(qty),
                "stopLoss": None,
                "takeProfit": None,
            })
        return positions

    try:
        future = asyncio.run_coroutine_threadsafe(_get_positions(), loop)
        return jsonify(future.result(timeout=10))
    except Exception as e:
        print(f"Ошибка получения позиций {symbol}: {e}")
        return jsonify([])


@sock.route("/ws")
def ws_handler(ws):
    loop_ready_event.wait(timeout=5)
    loop = quik_holder["loop"]
    if loop is None:
        return

    out_queue: queue.Queue[str] = queue.Queue(maxsize=100)
    stop_event = threading.Event()
    sub_lock = threading.Lock()
    subscription = {"symbol": None, "interval": "24"}
    last_sent = {"key": None, "bar": None}

    async def poll_current_candle():
        while not stop_event.is_set():
            with sub_lock:
                symbol = subscription["symbol"]
                interval_str = subscription["interval"]

            quik = quik_holder["quik"]
            if symbol and quik_holder["ready"] and quik is not None:
                try:
                    candle_interval = get_quik_interval(interval_str)
                    daily_or_higher = interval_str in DAILY_OR_HIGHER
                    bars = await quik.candles.get_last_candles(QUIK_CLASSCODE, symbol, candle_interval, 1)
                    if bars and not stop_event.is_set():
                        bar_data = serialize_bar(bars[0], daily_or_higher=daily_or_higher)
                        key = (symbol, interval_str)
                        if last_sent["key"] != key or last_sent["bar"] != bar_data:
                            last_sent["key"] = key
                            last_sent["bar"] = bar_data
                            payload = json.dumps({
                                "type": "bar",
                                "symbol": symbol,
                                "interval": interval_str,
                                "closed": False,
                                "data": bar_data,
                            })
                            try:
                                out_queue.put_nowait(payload)
                            except queue.Full:
                                pass
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    print(f"Ошибка WS-опроса {symbol} ({interval_str}): {e}")

            await asyncio.sleep(1.5)

    poll_future = asyncio.run_coroutine_threadsafe(poll_current_candle(), loop)
    print("WebSocket клиент подключился")

    try:
        while not stop_event.is_set():
            msg = ws.receive(timeout=0.2)
            if msg is not None:
                try:
                    data = json.loads(msg)
                    if data.get("type") == "subscribe":
                        new_symbol = str(data.get("symbol", "")).strip().upper()
                        new_interval = str(data.get("interval", "24")).strip()
                        if new_symbol:
                            with sub_lock:
                                subscription["symbol"] = new_symbol
                                subscription["interval"] = new_interval
                            last_sent["key"] = None
                            last_sent["bar"] = None
                            print(f"WS подписка: {new_symbol} ({new_interval})")
                except json.JSONDecodeError:
                    pass

            # Отправка строго из потока WebSocket
            while True:
                try:
                    payload = out_queue.get_nowait()
                except queue.Empty:
                    break
                ws.send(payload)
    except Exception as e:
        print(f"WebSocket отключен: {e}")
    finally:
        stop_event.set()
        poll_future.cancel()
        print("WebSocket клиент завершил работу")


if __name__ == "__main__":
    if not QUIK_ACCOUNT:
        print("ВНИМАНИЕ: QUIK_ACCOUNT не задан! Отправка заявок (/trade) будет заблокирована.")
    threading.Thread(target=start_quik_connection, daemon=True).start()
    print("Сервер запущен на http://localhost:5000")
    app.run(port=5000, debug=False, threaded=True)