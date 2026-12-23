"""Async WebSocket client for webQUIK."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import ssl
import uuid
import zlib
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import certifi
import websockets
from websockets.asyncio.client import ClientConnection

from .protocol import (
    BOOK_TO_RESPONSE,
    MSG_BOOK_CASH_LIMITS,
    MSG_BOOK_DEPO_LIMITS,
    MSG_BOOK_ORDERS,
    MSG_BOOK_PORTFOLIO,
    MSG_BOOK_STOP_ORDERS,
    MSG_BOOK_TRADES,
    MSG_LOGOUT,
    MSG_STATUS_CHECK,
    RSP_CASH_LIMITS,
    RSP_CLASS_UPDATE,
    RSP_DEPO_LIMITS,
    RSP_KILL_ORDER,
    RSP_LOGIN,
    RSP_ORDERS,
    RSP_PIN,
    RSP_PORTFOLIO,
    RSP_PROFILE_GATEWAY,
    RSP_QUOTES,
    RSP_SECURITY_INFO,
    RSP_SEND_ORDER,
    RSP_STATUS,
    RSP_STOP_ORDERS,
    RSP_TRADES,
    RSP_TRAN_REPLY,
    WS_SUBPROTOCOL,
    build_book,
    build_kill_order,
    build_login,
    build_order,
    build_pin,
    build_quotes,
    build_security_info,
    encode_message,
    extract_msgid,
    parse_message,
)

logger = logging.getLogger(__name__)

TRADE_RESPONSES = {RSP_SEND_ORDER, RSP_KILL_ORDER}


class WebQuikError(RuntimeError):
    """Ошибка с текстом, который можно показать пользователю."""


class WebQuikTimeout(WebQuikError):
    """webQUIK не ответил вовремя."""


class WebQuikDisconnected(WebQuikError):
    """Соединение с webQUIK оборвалось."""

    def __init__(self) -> None:
        super().__init__("Соединение с webQUIK оборвалось. Войдите заново.")


def build_ssl_context() -> ssl.SSLContext | None:
    verify = os.environ.get("WEBQUIK_SSL_VERIFY", "true").lower() not in {"0", "false", "no"}
    if not verify:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

    ctx = ssl.create_default_context(cafile=certifi.where())
    for extra_ca in _extra_ca_paths():
        ctx.load_verify_locations(cafile=str(extra_ca))
    return ctx


def _extra_ca_paths() -> list[Path]:
    paths: list[Path] = []
    env_ca = os.environ.get("WEBQUIK_CA_BUNDLE")
    if env_ca:
        paths.append(Path(env_ca).expanduser())
    for base in (Path("/app/certs"), Path(__file__).resolve().parents[2] / "certs"):
        for name in ("sberca-chain.pem", "russian-trusted-ca.pem"):
            paths.append(base / name)
    return [p for p in dict.fromkeys(paths) if p.is_file()]


UINT64_FIELDS: dict[int, list[str]] = {
    21002: ["number", "stopnumber", "co_order_num"],
    21003: ["number", "n_order"],
    21009: ["ordernum"],
    21081: ["seq_number", "orderNum", "stopOrderNum"],
}


class ConnectionState(str, Enum):
    DISCONNECTED = "disconnected"
    CONNECTING = "connecting"
    CONNECTED = "connected"
    AUTHENTICATED = "authenticated"
    PIN_REQUIRED = "pin_required"


@dataclass
class WebQuikSession:
    host: str = "webquik.sberbank.ru"
    login: str = ""
    sid: str = field(default_factory=lambda: str(uuid.uuid4()))
    state: ConnectionState = ConnectionState.DISCONNECTED
    login_response: dict[str, Any] | None = None
    class_list: list[dict[str, Any]] = field(default_factory=list)
    securities: dict[str, dict[str, Any]] = field(default_factory=dict)
    orders: list[dict[str, Any]] = field(default_factory=list)
    stop_orders: list[dict[str, Any]] = field(default_factory=list)
    trades: list[dict[str, Any]] = field(default_factory=list)
    cash_limits: list[dict[str, Any]] = field(default_factory=list)
    depo_limits: list[dict[str, Any]] = field(default_factory=list)
    portfolio: list[dict[str, Any]] = field(default_factory=list)
    quotes: dict[str, Any] = field(default_factory=dict)
    security_info: dict[str, Any] = field(default_factory=dict)
    messages: list[dict[str, Any]] = field(default_factory=list)
    last_error: str | None = None


@dataclass(eq=False)
class _Waiter:
    msgid: int
    match: Callable[[dict[str, Any]], bool] | None
    future: asyncio.Future[dict[str, Any]]


def _is_instrument_key(key: str, class_code: str, sec_code: str) -> bool:
    """Ключ вида КЛАСС?БУМАГА, где ? - любой один символ-разделитель."""
    return (
        len(key) == len(class_code) + len(sec_code) + 1
        and key.startswith(class_code)
        and key.endswith(sec_code)
    )


def _message_codes(message: dict[str, Any]) -> tuple[Any, Any]:
    return message.get("ccode", message.get("c")), message.get("scode", message.get("s"))


def _quote_for(message: dict[str, Any], class_code: str, sec_code: str) -> Any:
    """Стакан именно по этой бумаге или None, если сообщение про другую."""
    quotes = message.get("quotes")
    if isinstance(quotes, dict):
        for key, value in quotes.items():
            if _is_instrument_key(key, class_code, sec_code):
                return value
    if _message_codes(message) == (class_code, sec_code):
        return message
    return None


class WebQuikClient:
    # webQUIK often ignores WebSocket protocol pings; tight ping_timeout drops the session.
    # Keep the socket quiet and use application msgid status-check instead.
    _WS_PING_INTERVAL: float | None = None
    _APP_KEEPALIVE_SEC: float = 60.0
    _KEEPALIVE_MAX_FAILURES: int = 3
    _TRADE_TIMEOUT_SEC: float = 30.0
    _LATE_REPLY_SEC: float = 5.0

    def __init__(self, host: str = "webquik.sberbank.ru") -> None:
        self.host = host
        self.session = WebQuikSession(host=host)
        self._ws: ClientConnection | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._keepalive_task: asyncio.Task[None] | None = None
        self._profile_ready = asyncio.Event()
        self._login_event = asyncio.Event()
        self._pin_event = asyncio.Event()
        self._waiters: list[_Waiter] = []
        self._lock = asyncio.Lock()
        self._info_lock = asyncio.Lock()
        # Ответ на заявку не содержит её номера, поэтому заявки идут строго по одной,
        # а не дождавшиеся ответа считаются: иначе поздний ответ достанется следующей.
        self._trade_locks: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._trade_replies: dict[int, asyncio.Queue[dict[str, Any] | None]] = {}
        self._missed_replies: defaultdict[int, int] = defaultdict(int)

    @property
    def ws_url(self) -> str:
        return f"wss://{self.host}/quik"

    async def connect(self) -> None:
        if self._ws and self.session.state not in {
            ConnectionState.DISCONNECTED,
        }:
            return
        self.session.state = ConnectionState.CONNECTING
        self._profile_ready.clear()
        self._login_event.clear()
        self._pin_event.clear()
        self._missed_replies.clear()
        try:
            self._ws = await websockets.connect(
                self.ws_url,
                subprotocols=[WS_SUBPROTOCOL],
                ping_interval=self._WS_PING_INTERVAL,
                max_size=16 * 1024 * 1024,
                ssl=build_ssl_context(),
                origin=f"https://{self.host}",
                user_agent_header=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                ),
            )
        except (OSError, websockets.WebSocketException) as exc:
            self.session.state = ConnectionState.DISCONNECTED
            raise WebQuikError(f"Не удалось подключиться к {self.host}: {exc}") from exc
        self.session.state = ConnectionState.CONNECTED
        self._reader_task = asyncio.create_task(self._read_loop())
        try:
            await asyncio.wait_for(self._profile_ready.wait(), timeout=30)
        except asyncio.TimeoutError:
            logger.warning("Profile gateway message (26000) not received within timeout")

    async def login(self, login: str, password: str, *, lang: str = "ru") -> dict[str, Any]:
        await self.connect()
        assert self._ws is not None
        self.session.login = login
        self._login_event.clear()
        self._pin_event.clear()
        payload = build_login(login, password, sid=self.session.sid, lang=lang)
        await self._send(payload)
        try:
            await asyncio.wait_for(self._login_event.wait(), timeout=60)
        except asyncio.TimeoutError as exc:
            raise WebQuikTimeout("webQUIK не ответил на вход за 60 секунд") from exc

        if self.session.state == ConnectionState.PIN_REQUIRED:
            return {
                "status": "pin_required",
                "message": "SMS/PIN confirmation required. Call submit_pin with the code.",
            }
        if self.session.login_response is None:
            raise WebQuikError(self.session.last_error or "Вход не выполнен: сервер не объяснил причину")
        self._start_keepalive()
        return self._format_login_result(self.session.login_response)

    async def submit_pin(self, pin: str) -> dict[str, Any]:
        if self.session.state != ConnectionState.PIN_REQUIRED:
            raise WebQuikError("Для этой сессии код не нужен")
        self._pin_event.clear()
        await self._send(build_pin(pin))
        try:
            await asyncio.wait_for(self._pin_event.wait(), timeout=120)
        except asyncio.TimeoutError as exc:
            raise WebQuikTimeout("webQUIK не ответил на код за 120 секунд") from exc
        if self.session.login_response is None:
            raise WebQuikError(self.session.last_error or "Код не принят")
        self._start_keepalive()
        return self._format_login_result(self.session.login_response)

    async def disconnect(self) -> None:
        if self._ws and self.session.state != ConnectionState.DISCONNECTED:
            try:
                await self._send({"msgid": MSG_LOGOUT})
            except Exception:
                logger.debug("Logout send failed", exc_info=True)
        await self._close()

    async def status_check(self) -> dict[str, Any]:
        return await self.request({"msgid": MSG_STATUS_CHECK}, RSP_STATUS, timeout=10)

    async def _book(self, msgid: int, *, timeout: float = 5.0, settle: float = 0.5) -> bool:
        """Запрашивает таблицу. False - сервер не прислал ни одной строки."""
        try:
            await self.request(build_book(msgid), BOOK_TO_RESPONSE[msgid], timeout=timeout)
        except WebQuikTimeout:
            return False
        await asyncio.sleep(settle)  # остальные строки той же таблицы
        return True

    async def book_orders(self) -> tuple[list[dict[str, Any]], bool]:
        received = await self._book(MSG_BOOK_ORDERS)
        return list(self.session.orders), received

    async def book_stop_orders(self) -> tuple[list[dict[str, Any]], bool]:
        received = await self._book(MSG_BOOK_STOP_ORDERS)
        return list(self.session.stop_orders), received

    async def book_trades(self) -> tuple[list[dict[str, Any]], bool]:
        received = await self._book(MSG_BOOK_TRADES)
        return list(self.session.trades), received

    async def book_portfolio(self) -> tuple[list[dict[str, Any]], bool]:
        received = await self._book(MSG_BOOK_PORTFOLIO, timeout=10)
        return list(self.session.portfolio), received

    async def book_limits(self) -> tuple[dict[str, list[dict[str, Any]]], bool]:
        # Clear then merge streamed rows so a late USD line does not wipe SBER.
        self.session.cash_limits = []
        self.session.depo_limits = []
        cash, depo = await asyncio.gather(
            self._book(MSG_BOOK_CASH_LIMITS, settle=2.0),
            self._book(MSG_BOOK_DEPO_LIMITS, settle=2.0),
        )
        limits = {
            "cash": list(self.session.cash_limits),
            "depo": list(self.session.depo_limits),
        }
        return limits, cash and depo

    async def get_quotes(self, class_code: str, sec_code: str, depth: int = 10) -> dict[str, Any]:
        # После подписки обновления по прежним бумагам продолжают приходить,
        # поэтому берём только сообщение про запрошенную.
        others: set[str] = set()

        def is_ours(message: dict[str, Any]) -> bool:
            if _quote_for(message, class_code, sec_code) is not None:
                return True
            quotes = message.get("quotes")
            others.update(list(quotes)[:5] if isinstance(quotes, dict) else [f"поля {sorted(message)[:10]}"])
            return False

        key = f"{class_code}|{sec_code}"
        try:
            message = await self.request(
                build_quotes(class_code, sec_code, depth), RSP_QUOTES, match=is_ours, timeout=10
            )
        except WebQuikTimeout as exc:
            details = f" Пришли только: {sorted(others)[:10]}." if others else ""
            raise WebQuikTimeout(f"Нет стакана по {key} за 10 секунд.{details}") from exc
        quote = _quote_for(message, class_code, sec_code)
        self.session.quotes[key] = quote
        return {key: quote}

    async def get_security_info(self, class_code: str, sec_code: str) -> dict[str, Any]:
        def is_ours(message: dict[str, Any]) -> bool:
            return _message_codes(message) in {(class_code, sec_code), (None, None)}

        async with self._info_lock:  # ответ без кодов бумаги иначе не отличить от чужого
            message = await self.request(
                build_security_info(class_code, sec_code), RSP_SECURITY_INFO, match=is_ours, timeout=10
            )
        self.session.security_info[f"{class_code}|{sec_code}"] = message
        return message

    async def send_order(
        self,
        *,
        class_code: str,
        sec_code: str,
        account: str,
        client_code: str,
        quantity: int,
        sell: bool = False,
        is_market: bool = False,
        price: float = 0.0,
    ) -> dict[str, Any]:
        payload = build_order(
            class_code=class_code,
            sec_code=sec_code,
            account=account,
            client_code=client_code,
            quantity=quantity,
            sell=sell,
            is_market=is_market,
            price=price,
        )
        return await self._trade_request(payload, RSP_SEND_ORDER)

    async def cancel_order(self, order_number: str | int, class_code: str) -> dict[str, Any]:
        return await self._trade_request(build_kill_order(order_number, class_code), RSP_KILL_ORDER)

    async def _trade_request(self, payload: dict[str, Any], response_msgid: int) -> dict[str, Any]:
        """Отправляет заявку или её снятие.

        Если ответа нет или его нельзя уверенно отнести к этой заявке, возвращает
        status=unknown, а не ошибку: заявка могла дойти, и повтор её удвоит.
        """
        async with self._trade_locks[response_msgid]:
            if self.session.state != ConnectionState.AUTHENTICATED:
                raise WebQuikError("Не отправлено: нет соединения с webQUIK. Войдите заново.")
            replies: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
            self._trade_replies[response_msgid] = replies
            needed = self._missed_replies[response_msgid] + 1
            received: list[dict[str, Any]] = []
            reason = "webQUIK не подтвердил вовремя"
            try:
                await self._send(payload)
                timeout = self._TRADE_TIMEOUT_SEC
                while len(received) < needed:
                    reply = await asyncio.wait_for(replies.get(), timeout)
                    if reply is None:
                        reason = "соединение с webQUIK оборвалось"
                        break
                    received.append(reply)
                    timeout = self._LATE_REPLY_SEC
            except TimeoutError:
                pass
            except WebQuikDisconnected:
                reason = "соединение с webQUIK оборвалось"
            finally:
                del self._trade_replies[response_msgid]
                self._missed_replies[response_msgid] = needed - len(received)

        if len(received) == needed == 1:
            return {"status": "reply_received", "reply": received[0]}
        if len(received) == needed:
            reason = "вместе с ответом пришёл опоздавший ответ на прошлую заявку, и их не различить"
        return {
            "status": "unknown",
            "message": (
                f"Результат неизвестен: {reason}. НЕ отправляйте повторно, "
                "сначала проверьте webquik_get_orders и webquik_get_trades."
            ),
            "unmatched_replies": received,
        }

    async def request(
        self,
        payload: dict[str, Any],
        response_msgid: int,
        *,
        match: Callable[[dict[str, Any]], bool] | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        waiter = _Waiter(response_msgid, match, asyncio.get_running_loop().create_future())
        self._waiters.append(waiter)  # до отправки, чтобы не пропустить быстрый ответ
        try:
            await self._send(payload)
            return await asyncio.wait_for(waiter.future, timeout)
        except TimeoutError as exc:
            raise WebQuikTimeout(f"webQUIK не ответил за {timeout:.0f} секунд") from exc
        finally:
            self._waiters.remove(waiter)
            waiter.future.cancel()

    def list_classes(self) -> list[dict[str, Any]]:
        return list(self.session.class_list)

    def search_securities(self, query: str, *, class_code: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        q = query.lower()
        results: list[dict[str, Any]] = []
        for cls in self.session.class_list:
            if class_code and cls.get("ccode") != class_code:
                continue
            for sec in cls.get("secList") or []:
                scode = str(sec.get("scode", ""))
                sname = str(sec.get("sname", ""))
                if q in scode.lower() or q in sname.lower():
                    results.append(
                        {
                            "class_code": cls.get("ccode"),
                            "class_name": cls.get("cname"),
                            "sec_code": scode,
                            "sec_name": sname,
                            "lot_size": sec.get("lotsize"),
                            "price_step": sec.get("price_step"),
                        }
                    )
                    if len(results) >= limit:
                        return results
        return results

    def snapshot(self) -> dict[str, Any]:
        return {
            "host": self.host,
            "state": self.session.state.value,
            "login": self.session.login,
            "classes": len(self.session.class_list),
            "orders": len(self.session.orders),
            "trades": len(self.session.trades),
            "portfolio_positions": len(self.session.portfolio),
            "last_error": self.session.last_error,
        }

    async def _send(self, payload: dict[str, Any]) -> None:
        if not self._ws:
            raise WebQuikError("Нет соединения с webQUIK")
        raw = encode_message(payload)
        try:
            async with self._lock:
                await self._ws.send(raw)
        except websockets.ConnectionClosed as exc:
            raise WebQuikDisconnected from exc

    def _start_keepalive(self) -> None:
        if self._keepalive_task and not self._keepalive_task.done():
            return
        self._keepalive_task = asyncio.create_task(self._keepalive_loop())

    async def _stop_keepalive(self) -> None:
        task = self._keepalive_task
        self._keepalive_task = None
        if task:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _keepalive_loop(self) -> None:
        failures = 0
        while True:
            await asyncio.sleep(self._APP_KEEPALIVE_SEC)
            if self.session.state != ConnectionState.AUTHENTICATED or not self._ws:
                return
            try:
                await self.status_check()
                failures = 0
            except WebQuikError as exc:
                failures += 1
                logger.warning("webQUIK keepalive failed %d time(s): %s", failures, exc)
                if failures >= self._KEEPALIVE_MAX_FAILURES:
                    self.session.last_error = "webQUIK перестал отвечать, войдите заново"
                    self.session.state = ConnectionState.DISCONNECTED
                    await self._ws.close()
                    return

    async def _close(self) -> None:
        await self._stop_keepalive()
        if self._reader_task:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except asyncio.CancelledError:
                pass
            self._reader_task = None
        if self._ws:
            await self._ws.close()
            self._ws = None
        self.session.state = ConnectionState.DISCONNECTED

    async def _read_loop(self) -> None:
        assert self._ws is not None
        try:
            async for message in self._ws:
                try:
                    await self._handle_raw_message(message)
                except Exception:
                    # Одно непонятное сообщение не повод терять сессию
                    logger.exception("Skipped unexpected webQUIK message")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.session.last_error = str(exc)
            logger.warning("webQUIK connection lost: %s", exc)
        finally:
            self.session.state = ConnectionState.DISCONNECTED
            self._fail_pending()
            await self._stop_keepalive()

    def _fail_pending(self) -> None:
        """Сразу сообщает всем ожидающим, что ответа не будет."""
        for waiter in self._waiters:
            if not waiter.future.done():
                waiter.future.set_exception(WebQuikDisconnected())
        for replies in self._trade_replies.values():
            replies.put_nowait(None)
        self._profile_ready.set()
        self._login_event.set()
        self._pin_event.set()

    async def _handle_raw_message(self, message: str | bytes) -> None:
        if isinstance(message, bytes):
            text = self._decode_payload(message)
        else:
            text = message
        await self._dispatch(parse_message(self._fix_uint64_json(text)))

    def _decode_payload(self, payload: bytes) -> str:
        if payload[:1] == b"{":
            return payload.decode("utf-8", errors="replace")
        for wbits in (zlib.MAX_WBITS, -zlib.MAX_WBITS):
            try:
                return zlib.decompress(payload, wbits).decode("utf-8", errors="replace")
            except zlib.error:
                continue
        return payload.decode("utf-8", errors="replace")

    def _fix_uint64_json(self, text: str) -> str:
        match = re.search(r'"msgid"\:(\d+)', text)
        if not match:
            return text
        msgid = int(match.group(1))
        fields = UINT64_FIELDS.get(msgid)
        if not fields:
            return text
        pattern = re.compile(rf'((?:{"|".join(fields)})"\:)(\d+)', re.MULTILINE)
        return pattern.sub(r'\1"\2"', text)

    async def _dispatch(self, message: dict[str, Any]) -> None:
        msgid = extract_msgid(message)
        if msgid is None:
            return
        body = {k: v for k, v in message.items() if k != "msgid"}

        if msgid == RSP_PROFILE_GATEWAY:
            self._profile_ready.set()
            return

        if msgid in {RSP_LOGIN, 20006}:
            await self._handle_login(body)
            return

        if msgid == RSP_PIN:
            await self._handle_pin(body)
            return

        if msgid == RSP_CLASS_UPDATE:
            self._store_class_update(body)
            return

        if msgid == RSP_ORDERS:
            self._store_orders(body)
        elif msgid == RSP_STOP_ORDERS:
            self._store_stop_orders(body)
        elif msgid == RSP_TRADES:
            self._store_trades(body)
        elif msgid == RSP_CASH_LIMITS:
            self._store_cash_limits(body)
        elif msgid == RSP_DEPO_LIMITS:
            self._store_depo_limits(body)
        elif msgid == RSP_PORTFOLIO:
            self._store_portfolio(body)
        elif msgid == RSP_QUOTES:
            self._store_quote_update(body)
        elif msgid == RSP_SECURITY_INFO:
            self.session.security_info["_last"] = body
        elif msgid == RSP_TRAN_REPLY:
            self.session.messages.append({"type": "tran_reply", **body})

        if msgid in TRADE_RESPONSES:
            replies = self._trade_replies.get(msgid)
            if replies is not None:
                replies.put_nowait(message)
            elif self._missed_replies[msgid] > 0:
                self._missed_replies[msgid] -= 1
                logger.warning("Late webQUIK reply to an earlier order: %s", message)
            return

        for waiter in self._waiters:
            if waiter.msgid == msgid and not waiter.future.done():
                if waiter.match is None or waiter.match(message):
                    waiter.future.set_result(message)

    async def _handle_login(self, body: dict[str, Any]) -> None:
        result_code = body.get("resultCode")
        auth_mode = body.get("authMode")
        if result_code == 0:
            self.session.login_response = body
            self.session.state = ConnectionState.AUTHENTICATED
            self._store_login_classes(body)
            self._login_event.set()
            self._pin_event.set()
            return
        if auth_mode is not None and result_code not in {2, 3, 4, 5}:
            self.session.state = ConnectionState.PIN_REQUIRED
            self.session.last_error = body.get("serverMessage") or "PIN required"
            self._login_event.set()
            return
        self.session.last_error = body.get("serverMessage") or f"Login failed with resultCode={result_code}"
        self.session.state = ConnectionState.CONNECTED
        self._login_event.set()

    async def _handle_pin(self, body: dict[str, Any]) -> None:
        waiting_for_pin = self.session.state == ConnectionState.PIN_REQUIRED
        if body.get("resultCode") == 0:
            self.session.login_response = body
            self.session.state = ConnectionState.AUTHENTICATED
            self._store_login_classes(body)
            self._start_keepalive()
        elif waiting_for_pin:
            self.session.last_error = body.get("serverMessage") or "PIN rejected"
        # Unsolicited PIN rejects (SMS noise) must not overwrite a healthy session error.
        self._pin_event.set()

    def _store_login_classes(self, body: dict[str, Any]) -> None:
        classes = body.get("classList") or []
        if classes:
            self.session.class_list = classes
            for cls in classes:
                self._store_class_update({"classList": [cls]})

    def _store_class_update(self, body: dict[str, Any]) -> None:
        for cls in body.get("classList") or []:
            ccode = cls.get("ccode")
            if not ccode:
                continue
            existing = next((c for c in self.session.class_list if c.get("ccode") == ccode), None)
            if existing:
                existing.update(cls)
            else:
                self.session.class_list.append(cls)
            for sec in cls.get("secList") or []:
                scode = sec.get("scode")
                if scode:
                    self.session.securities[f"{ccode}|{scode}"] = sec

    @staticmethod
    def _rows(body: dict[str, Any], *names: str) -> list[dict[str, Any]]:
        rows: Any = [body] if body else []
        for name in names:
            if name in body:
                rows = body[name] or []
                break
        if isinstance(rows, dict):
            rows = [rows]
        return [row for row in rows if isinstance(row, dict)]

    @staticmethod
    def _merge_by_number(
        existing: list[dict[str, Any]], incoming: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        if any(row.get("number") is None for row in incoming):
            return incoming  # без номеров строки не сопоставить, считаем это полным списком
        merged = {str(row["number"]): row for row in existing if row.get("number") is not None}
        for row in incoming:
            key = str(row["number"])
            merged[key] = {**merged.get(key, {}), **row}
        return list(merged.values())

    def _store_orders(self, body: dict[str, Any]) -> None:
        self.session.orders = self._merge_by_number(self.session.orders, self._rows(body, "data", "orders"))

    def _store_stop_orders(self, body: dict[str, Any]) -> None:
        self.session.stop_orders = self._merge_by_number(
            self.session.stop_orders, self._rows(body, "data", "orders")
        )

    def _store_trades(self, body: dict[str, Any]) -> None:
        self.session.trades = self._merge_by_number(self.session.trades, self._rows(body, "data", "trades"))

    def _store_cash_limits(self, body: dict[str, Any]) -> None:
        self.session.cash_limits = self._merge_limit_rows(
            self.session.cash_limits,
            self._rows(body, "data"),
            key_fields=("mid", "valut", "tag", "ucode", "limit_kind", "firmid"),
        )

    def _store_depo_limits(self, body: dict[str, Any]) -> None:
        self.session.depo_limits = self._merge_limit_rows(
            self.session.depo_limits,
            self._rows(body, "data"),
            key_fields=("did", "trdacc", "scode", "ccode", "ucode", "limit_kind"),
        )

    @staticmethod
    def _merge_limit_rows(
        existing: list[dict[str, Any]],
        incoming: list[dict[str, Any]],
        *,
        key_fields: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        merged: dict[tuple[Any, ...], dict[str, Any]] = {}
        for row in existing + list(incoming):
            if not isinstance(row, dict):
                continue
            if "msgid" in row and len(row) <= 2 and "data" not in row:
                continue
            key = tuple(row.get(field) for field in key_fields)
            if all(v is None for v in key):
                continue
            merged[key] = row
        return list(merged.values())

    def _store_portfolio(self, body: dict[str, Any]) -> None:
        rows = self._rows(body, "data", "portfolio")
        key_fields = ("firmid", "ucode", "clientCode", "limit_kind", "tag", "valut")
        if len(rows) == 1 and any(rows[0].get(name) is not None for name in key_fields):
            # Одна строка - обновление. Несколько строк - полный список.
            rows = self._merge_limit_rows(self.session.portfolio, rows, key_fields=key_fields)
        self.session.portfolio = rows

    def _store_quote_update(self, body: dict[str, Any]) -> None:
        quotes = body.get("quotes")
        if isinstance(quotes, dict):
            self.session.quotes.update(quotes)
        else:
            self.session.quotes["_last"] = body

    def _format_login_result(self, body: dict[str, Any]) -> dict[str, Any]:
        accounts = body.get("trdAccList") or []
        client_codes = body.get("clientCodesList") or []
        return {
            "status": "authenticated",
            "result_code": body.get("resultCode"),
            "trade_session": body.get("tradeSession"),
            "days_before_password_change": body.get("daysBeforePassChange"),
            "classes_count": len(body.get("classList") or self.session.class_list),
            "trading_accounts": accounts,
            "client_codes": client_codes,
            "server_message": body.get("serverMessage"),
        }
