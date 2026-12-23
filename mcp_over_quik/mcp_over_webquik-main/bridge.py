import asyncio
import datetime
import hmac
import inspect
import json
import math
import os
import queue
import re
import threading
import time
from decimal import Decimal

import flask_sock
from flask import Flask, jsonify, request
from flask_cors import CORS
from flask_sock import Sock
from quik_python import Quik
from quik_python.data_structures import CandleInterval, Transaction
from quik_python.data_structures.depo_limit_ex import LimitKind
from quik_python.data_structures.transaction_types import (
    TransactionAction,
    TransactionOperation,
    TransactionType,
)
from werkzeug.serving import WSGIRequestHandler

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

QUIK_HOST = os.getenv("QUIK_HOST", "localhost")
QUIK_CLASSCODE = os.getenv("QUIK_CLASSCODE", "TQBR")
QUIK_ACCOUNT = os.getenv("QUIK_ACCOUNT", "").strip()
QUIK_CLIENT_CODE = os.getenv("QUIK_CLIENT_CODE", "").strip()

# Доступ к мосту: только страницы с этих адресов и только с токеном
FRONTEND_ORIGINS = [
    origin.strip().rstrip("/")
    for origin in os.getenv("FRONTEND_ORIGINS", "http://localhost:5173").split(",")
    if origin.strip()
]
BRIDGE_TOKEN = os.getenv("BRIDGE_TOKEN", "").strip()
MAX_ORDER_LOTS = int(os.getenv("MAX_ORDER_LOTS", "0") or 0)  # 0 - без ограничения
MIN_TOKEN_LENGTH = 32

# Москва круглый год UTC+3 (не требует пакета tzdata на Windows)
MSK_TZ = datetime.timezone(datetime.timedelta(hours=3))
UTC_TZ = datetime.timezone.utc

INTERVALS = {
    **{str(i.value): i for i in CandleInterval if 1 <= i.value <= CandleInterval.H4.value},
    "24": CandleInterval.D1,
    "7": CandleInterval.W1,
    "31": CandleInterval.MN,
    "1M": CandleInterval.MN,
}

app = Flask(__name__)
CORS(
    app,
    origins=FRONTEND_ORIGINS,
    methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-Bridge-Token"],
)
# Без этого flask-sock 1.0+ отвечает 401 странице с другого порта.
# В старых версиях параметра нет, там адрес проверяет только check_access().
if hasattr(flask_sock, "OriginNotAllowed"):
    app.config["SOCK_SERVER_OPTIONS"] = {"cors_allowed_origins": FRONTEND_ORIGINS}
sock = Sock(app)


@app.before_request
def check_access():
    """Пропускает только запросы с разрешённого адреса и с верным токеном."""
    origin = request.headers.get("Origin")
    if origin is not None and origin not in FRONTEND_ORIGINS:
        return jsonify({"status": "error", "message": "Адрес страницы не разрешён"}), 403

    # Предварительный запрос браузера (preflight) приходит без токена и ничего не выполняет
    if request.method == "OPTIONS":
        return None

    token = request.headers.get("X-Bridge-Token", "")
    if not token and request.path == "/ws":
        # Браузер не умеет добавлять заголовки к WebSocket, поэтому токен идёт в адресе
        token = request.args.get("token", "")
    if not BRIDGE_TOKEN or not hmac.compare_digest(token.encode(), BRIDGE_TOKEN.encode()):
        return jsonify({"status": "error", "message": "Неверный или пустой токен моста"}), 401
    return None


class TokenHidingRequestHandler(WSGIRequestHandler):
    """Не пишет токен из адреса WebSocket в журнал."""

    def log_request(self, code="-", size="-"):
        self.path = re.sub(r"(token=)[^&\s]*", r"\1***", getattr(self, "path", ""))
        super().log_request(code, size)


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


class BridgeError(Exception):
    """Ошибка с текстом, который можно показать на странице."""

    def __init__(self, message: str, http_status: int, status: str = "error"):
        super().__init__(message)
        self.http_status = http_status
        self.status = status


@app.errorhandler(BridgeError)
def handle_bridge_error(e: BridgeError):
    print(f"Ошибка {request.path}: {e}")
    return jsonify({"status": e.status, "message": str(e), "error": str(e)}), e.http_status


def parse_ticker(raw) -> str:
    # Символы | и " изменили бы сам запрос к QUIK
    ticker = str(raw or "").strip().upper()
    if not re.fullmatch(r"[A-Z0-9_@.\-]{1,32}", ticker):
        raise BridgeError(f"Некорректный тикер: {ticker!r}", 400)
    return ticker


def parse_interval(raw) -> CandleInterval:
    interval = INTERVALS.get(str(raw).strip())
    if interval is None:
        raise BridgeError(f"Интервал {raw!r} не поддерживается. Доступны: {', '.join(INTERVALS)}", 400)
    return interval


def to_millis(quik_time, interval=None) -> int | None:
    dt = quik_time.to_datetime() if quik_time else None
    if dt is None:
        return None
    if interval in (CandleInterval.D1, CandleInterval.W1, CandleInterval.MN):
        # По документации TradeCanvas дневные/недельные/месячные свечи в 00:00 UTC
        dt = datetime.datetime(dt.year, dt.month, dt.day, tzinfo=UTC_TZ)
    else:
        dt = dt.replace(tzinfo=MSK_TZ)
    return int(dt.timestamp() * 1000)


# QUIK отвечает по порядку и не подписывает ответы. Если бросить запрос на полпути,
# его ответ достанется следующему, и дальше все цены будут от чужих бумаг.
# Поэтому запросы идут по одному, а после прерванного соединение открывается заново.
quik_lock = asyncio.Lock()


def drop_quik_connection(quik):
    service = quik._quik_service
    if service._writer is not None:
        service._writer.close()
    service._reader = service._writer = None


async def quik_call(quik, func, *args):
    async with quik_lock:
        try:
            return await func(*args)
        except BaseException:
            drop_quik_connection(quik)
            raise


def run_on_quik(func, timeout: float):
    """Выполняет func(quik) в потоке QUIK и ждёт результат."""
    quik = quik_holder["quik"]
    if not quik_holder["ready"] or quik is None:
        raise BridgeError("QUIK не подключен", 503)
    future = asyncio.run_coroutine_threadsafe(
        asyncio.wait_for(func(quik), timeout), quik_holder["loop"]
    )
    try:
        return future.result(timeout=timeout + 5)
    except BridgeError:
        raise
    except TimeoutError as e:
        raise BridgeError(f"QUIK не ответил за {timeout:.0f} секунд", 504) from e
    except Exception as e:
        raise BridgeError(f"Ошибка QUIK: {e}", 502) from e


async def get_security(quik, symbol: str):
    """Описание бумаги или None, если в этом классе её нет."""

    async def request_info():
        try:
            return await quik.clazz.get_security_info(QUIK_CLASSCODE, symbol)
        except KeyError:  # так quik_python сообщает о пустом ответе QUIK
            return None

    return await quik_call(quik, request_info)


known_symbols: set[str] = set()


async def load_bars(quik, symbol: str, interval: CandleInterval, count: int) -> list[dict]:
    if symbol not in known_symbols:
        # Запрос свечей по несуществующей бумаге может навсегда занять скрипт в QUIK
        if not await get_security(quik, symbol):
            raise BridgeError(f"В классе {QUIK_CLASSCODE} нет бумаги {symbol}", 404)
        known_symbols.add(symbol)

    async def request_candles():
        bars = await quik.candles.get_last_candles(QUIK_CLASSCODE, symbol, interval, count)
        foreign = {b.sec_code for b in bars if b.sec_code and b.sec_code.upper() != symbol}
        if foreign:
            raise RuntimeError(f"вместо {symbol} пришли данные по {', '.join(foreign)}")
        return bars

    bars = await quik_call(quik, request_candles)
    return [bar for b in bars if (bar := serialize_bar(b, interval)) is not None]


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
                if not await quik_call(quik, check_alive, quik):
                    raise RuntimeError("QUIK не отвечает на is_service_alive()")

                quik_holder["quik"] = quik
                quik_holder["ready"] = True
                print("Подключение к QUIK успешно!")

                while True:
                    await asyncio.sleep(5)
                    if not await quik_call(quik, check_alive, quik):
                        raise RuntimeError("Потеряна связь с QUIK")
            except Exception as e:
                print(f"Ошибка QUIK: {e}. Повтор через 5 сек...")
            finally:
                quik_holder["ready"] = False
                quik_holder["quik"] = None
                if quik is not None:
                    drop_quik_connection(quik)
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


def serialize_bar(b, interval: CandleInterval) -> dict | None:
    bar_time = to_millis(b.datetime, interval)
    if bar_time is None:
        return None
    return {
        "time": bar_time,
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
    symbol = parse_ticker(request.args.get("symbol", "SBER"))
    interval = parse_interval(request.args.get("interval", "24"))
    try:
        count = max(1, min(int(request.args.get("count", "500")), 5000))
    except ValueError:
        count = 500
    return jsonify(run_on_quik(lambda quik: load_bars(quik, symbol, interval, count), timeout=15))


@app.route("/quotes", methods=["GET"])
def get_quotes():
    raw_symbols = [s for s in request.args.get("symbols", "").split(",") if s.strip()]
    symbols = list(dict.fromkeys(parse_ticker(s) for s in raw_symbols))
    if not symbols:
        return jsonify([])

    async def _get_quotes(quik):
        quotes = []
        for symbol in symbols:
            try:
                bars = await load_bars(quik, symbol, CandleInterval.D1, 2)
            except Exception as e:
                print(f"Ошибка котировки для {symbol}: {e}")
                continue
            if bars:
                quotes.append(
                    {"symbol": symbol, "last": bars[-1]["close"], "prevClose": bars[0]["close"]}
                )
        return quotes

    quotes = run_on_quik(_get_quotes, timeout=15)
    if not quotes:
        raise BridgeError(f"Нет котировок по {', '.join(symbols)}", 502)
    # Бумаг без данных в ответе нет: цена 0 выглядела бы как настоящая
    return jsonify(quotes)


def parse_order(data) -> Transaction:
    if not isinstance(data, dict):
        raise BridgeError("Ожидается объект JSON", 400)
    action = str(data.get("action", "")).strip().lower()
    if action not in ("buy", "sell"):
        raise BridgeError(f"Некорректное направление: {action!r}", 400)
    order_type = str(data.get("type", "")).strip().lower()
    if order_type not in ("market", "limit"):
        raise BridgeError(f"Тип заявки должен быть market или limit, получено {order_type!r}", 400)
    if data.get("stopLoss") or data.get("takeProfit"):
        raise BridgeError(
            "Заявка не отправлена: стоп-лосс и тейк-профит мост не поддерживает. "
            "Уберите их или выставьте в QUIK.",
            400,
        )

    raw_quantity = data.get("quantity")
    try:
        quantity = float(raw_quantity)
    except (TypeError, ValueError):
        quantity = 0
    if isinstance(raw_quantity, bool) or quantity <= 0 or not quantity.is_integer():
        raise BridgeError(f"Количество должно быть целым числом лотов больше нуля: {raw_quantity!r}", 400)
    if MAX_ORDER_LOTS and quantity > MAX_ORDER_LOTS:
        raise BridgeError(f"{quantity:.0f} лотов больше ограничения MAX_ORDER_LOTS={MAX_ORDER_LOTS}", 400)

    price = "0"
    if order_type == "limit":
        raw_price = data.get("price")
        try:
            value = float(raw_price)
        except (TypeError, ValueError):
            value = 0
        if not math.isfinite(value) or value <= 0:
            raise BridgeError(f"Некорректная цена: {raw_price!r}", 400)
        price = format(Decimal(str(value)).normalize(), "f")

    return Transaction(
        TRANS_ID=int(next_trans_id()),
        ACTION=TransactionAction.NEW_ORDER,
        CLASSCODE=QUIK_CLASSCODE,
        SECCODE=parse_ticker(data.get("ticker")),
        OPERATION=TransactionOperation.B if action == "buy" else TransactionOperation.S,
        TYPE=TransactionType.L if order_type == "limit" else TransactionType.M,
        QUANTITY=int(quantity),
        PRICE=price,
        ACCOUNT=QUIK_ACCOUNT,
        CLIENT_CODE=QUIK_CLIENT_CODE or None,
    )


@app.route("/trade", methods=["POST"])
def trade():
    if not QUIK_ACCOUNT:
        raise BridgeError("Не задан QUIK_ACCOUNT в .env", 500)
    transaction = parse_order(request.get_json(silent=True))
    started = threading.Event()

    async def _send(quik):
        async def send():
            await quik._quik_service._ensure_connection()
            started.set()  # с этого момента заявка могла уйти, даже если ответа не будет
            return await quik.send_transaction(transaction)

        result = await quik_call(quik, send)
        if transaction.error_message and "QUIK Lua error" not in transaction.error_message:
            # quik_python прячет таймаут и обрыв связи, а соединение после них непригодно
            drop_quik_connection(quik)
            raise RuntimeError(transaction.error_message)
        return result

    unknown = (
        "Результат неизвестен: QUIK не подтвердил заявку. Не отправляйте её повторно, "
        "сначала проверьте таблицу заявок в QUIK."
    )
    try:
        result = run_on_quik(_send, timeout=15)
    except BridgeError as e:
        if not started.is_set():
            raise BridgeError(f"Заявка не отправлена. {e}", e.http_status) from e
        print(f"Заявка {transaction.TRANS_ID}: {e}")
        raise BridgeError(unknown, 504, status="unknown") from e

    if result <= 0:
        reason = (transaction.error_message or "причина не указана").split("QUIK Lua error: ")[-1]
        raise BridgeError(f"QUIK отклонил заявку: {reason}", 422)
    return jsonify({
        "status": "success",
        "transId": str(transaction.TRANS_ID),
        "message": "Заявка отправлена в QUIK. Исполнение смотрите в таблице заявок.",
    })


def own_rows(rows, account_field: str) -> list:
    """Строки только по счёту из .env, если он задан."""
    own = [
        row
        for row in rows
        if (not QUIK_ACCOUNT or getattr(row, account_field) == QUIK_ACCOUNT)
        and (not QUIK_CLIENT_CODE or row.client_code == QUIK_CLIENT_CODE)
    ]
    if rows and not own:
        print("В QUIK есть строки, но все не по счёту из .env: проверьте QUIK_ACCOUNT и QUIK_CLIENT_CODE")
    return own


SELL_FLAG = 0x4  # бит 2 в поле flags таблицы сделок QUIK: сделка на продажу


@app.route("/fills", methods=["GET"])
def get_fills():
    symbol = parse_ticker(request.args.get("symbol", "SBER"))

    async def _get_fills(quik):
        trades = await quik_call(quik, quik.trading.get_trades, QUIK_CLASSCODE, symbol)
        return [
            {
                "id": str(t.trade_num),
                "orderId": str(t.order_num),
                "symbol": t.sec_code or symbol,
                "side": "sell" if int(t.flags or 0) & SELL_FLAG else "buy",
                "price": float(t.price),
                "quantity": int(t.qty),
                "time": to_millis(t.datetime),
            }
            for t in own_rows(trades, "account")
        ]

    return jsonify(run_on_quik(_get_fills, timeout=15))


@app.route("/positions", methods=["GET"])
def get_positions():
    symbol = parse_ticker(request.args.get("symbol", "SBER"))
    if QUIK_CLASSCODE in ("SPBFUT", "SPBOPT"):
        raise BridgeError("Позиции по фьючерсам и опционам мост не поддерживает", 501)

    async def _get_positions(quik):
        limits = await quik_call(quik, quik.trading.get_depo_limits, symbol)
        limits = [
            row
            for row in own_rows(limits, "trd_acc_id")
            if row.sec_code == symbol and row.limit_kind is not LimitKind.NOT_IMPLEMENTED
        ]
        if not limits:
            return []
        # Самый дальний срок расчётов (T1, T2) уже учитывает сегодняшние сделки
        farthest = max(row.limit_kind.value for row in limits)
        limits = [row for row in limits if row.limit_kind.value == farthest and row.current_bal]
        if not limits:
            return []

        info = await get_security(quik, symbol)
        lot_size = int(info.lot_size or 0) if info else 0
        if lot_size <= 0:
            raise RuntimeError(f"неизвестен размер лота {symbol}")
        shares = sum(float(row.current_bal) for row in limits)
        if shares == 0:
            return []
        entry_price = limits[0].wa_position_price or limits[0].awg_position_price or 0
        return [{
            "id": f"pos-{symbol}",
            "symbol": symbol,
            "side": "buy" if shares > 0 else "sell",
            "entryPrice": float(entry_price),
            # В лотах, как и в /trade: иначе закрытие позиции продало бы лишнее
            "quantity": abs(shares) / lot_size,
            "shares": abs(shares),
            "lotSize": lot_size,
            "stopLoss": None,
            "takeProfit": None,
        }]

    return jsonify(run_on_quik(_get_positions, timeout=15))


@sock.route("/ws")
def ws_handler(ws):
    loop_ready_event.wait(timeout=5)
    loop = quik_holder["loop"]
    if loop is None:
        return

    out_queue: queue.Queue[str] = queue.Queue(maxsize=100)
    stop_event = threading.Event()
    sub_lock = threading.Lock()
    subscription = {"symbol": None, "interval": "24"}  # уже проверенные значения
    last_sent = {"key": None, "bar": None}

    async def poll_current_candle():
        while not stop_event.is_set():
            with sub_lock:
                symbol = subscription["symbol"]
                interval_str = subscription["interval"]

            quik = quik_holder["quik"]
            if symbol and quik_holder["ready"] and quik is not None:
                try:
                    bars = await asyncio.wait_for(
                        load_bars(quik, symbol, INTERVALS[interval_str], 2), timeout=15
                    )
                    if bars and not stop_event.is_set():
                        current = bars[-1]
                        key = (symbol, interval_str)
                        previous = last_sent["bar"] if last_sent["key"] == key else None
                        updates = []
                        if previous and len(bars) > 1 and current["time"] > previous["time"]:
                            # Началась новая свеча: у прошлой могли измениться последние значения
                            updates.append((bars[0], True))
                        if previous != current:
                            updates.append((current, False))
                        try:
                            for bar, closed in updates:
                                out_queue.put_nowait(json.dumps({
                                    "type": "bar",
                                    "symbol": symbol,
                                    "interval": interval_str,
                                    "closed": closed,
                                    "data": bar,
                                }))
                            last_sent["key"] = key
                            last_sent["bar"] = current
                        except queue.Full:
                            pass  # эти же свечи уйдут при следующем опросе
                except Exception as e:
                    print(f"Ошибка WS-опроса {symbol} ({interval_str}): {e}")

            await asyncio.sleep(1.5)

    asyncio.run_coroutine_threadsafe(poll_current_candle(), loop)
    print("WebSocket клиент подключился")

    try:
        while not stop_event.is_set():
            msg = ws.receive(timeout=0.2)
            if msg is not None:
                try:
                    data = json.loads(msg)
                    if isinstance(data, dict) and data.get("type") == "subscribe":
                        new_symbol = parse_ticker(data.get("symbol"))
                        new_interval = str(data.get("interval", "24")).strip()
                        parse_interval(new_interval)
                        with sub_lock:
                            subscription["symbol"] = new_symbol
                            subscription["interval"] = new_interval
                        last_sent["key"] = None
                        last_sent["bar"] = None
                        print(f"WS подписка: {new_symbol} ({new_interval})")
                except BridgeError as e:
                    ws.send(json.dumps({"type": "error", "message": str(e)}))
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
        stop_event.set()  # опрос сам завершится, не бросая запрос к QUIK на полпути
        print("WebSocket клиент завершил работу")


if __name__ == "__main__":
    if len(BRIDGE_TOKEN) < MIN_TOKEN_LENGTH:
        raise SystemExit(
            f"Мост не запущен: задайте BRIDGE_TOKEN (не короче {MIN_TOKEN_LENGTH} символов) в .env.\n"
            'Создать токен: python -c "import secrets; print(secrets.token_urlsafe(48))"\n'
            "Если токен в .env уже есть, установите чтение .env: pip install python-dotenv"
        )
    if not QUIK_ACCOUNT:
        print("ВНИМАНИЕ: QUIK_ACCOUNT не задан! Отправка заявок (/trade) будет заблокирована.")
    if not QUIK_CLIENT_CODE:
        print("ВНИМАНИЕ: QUIK_CLIENT_CODE не задан, брокер может отклонять заявки.")
    threading.Thread(target=start_quik_connection, daemon=True).start()
    print("Сервер запущен на http://localhost:5000")
    app.run(port=5000, debug=False, threaded=True, request_handler=TokenHidingRequestHandler)