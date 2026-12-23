"""Имитации webQUIK и терминала QUIK. Ни один тест не подключается к настоящим."""

from __future__ import annotations

import asyncio
import json
import socket
import threading
import time

import websockets

WEBQUIK_PRICES = {"SBER": 300.0, "GAZP": 125.0}


class FakeWebQuik:
    """Сервер webQUIK: после первой подписки присылает стаканы и чужих бумаг."""

    def __init__(self) -> None:
        self.orders: list[dict] = []
        self.connections: list = []
        self.logouts = 0
        self.order_reply = True
        self.order_delay = 0.0
        self.port = 0

    async def __aenter__(self) -> FakeWebQuik:
        self._server = await websockets.serve(
            self._handle, "127.0.0.1", 0, subprotocols=["dumb-increment-protocol"]
        )
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_exc: object) -> None:
        self._server.close()
        await self._server.wait_closed()

    async def _handle(self, ws) -> None:
        self.connections.append(ws)
        login = ""
        subscribed: list[str] = []

        async def send(message: dict, delay: float = 0.0) -> None:
            await asyncio.sleep(delay)
            await ws.send(json.dumps(message))

        async def stream() -> None:
            while True:
                await asyncio.sleep(0.01)
                for sec in subscribed:
                    await send({"msgid": 21014, "quotes": {f"TQBR|{sec}": {"bid": WEBQUIK_PRICES[sec]}}})

        tasks = [asyncio.create_task(stream())]
        try:
            await send({"msgid": 26000})
            async for raw in ws:
                message = json.loads(raw)
                msgid = message["msgid"]
                if msgid == 10000:
                    if message["password"] == "bad":
                        await send({"msgid": 20000, "resultCode": 1, "serverMessage": "Неверный пароль"})
                        continue
                    login = message["login"]
                    await send({"msgid": 20000, "resultCode": 0, "trdAccList": [login], "classList": []})
                elif msgid == 10006:
                    self.logouts += 1
                elif msgid == 10008:
                    await send({"msgid": 20008})
                elif msgid == 11013:
                    await send({"msgid": 21013, "data": [{"owner": login}]})
                elif msgid == 11014:
                    sec = message["s"]
                    asyncio.get_running_loop().call_later(0.05, subscribed.append, sec)
                elif msgid == 12000:
                    self.orders.append({"login": login, **message})
                    if self.order_reply:
                        reply = {"msgid": 22000, "ref": message["scode"], "resultCode": 0}
                        tasks.append(asyncio.create_task(send(reply, self.order_delay)))
        except websockets.ConnectionClosed:
            pass
        finally:
            for task in tasks:
                task.cancel()


class FakeQuik:
    """Lua-скрипт QUIK: отвечает строго по порядку и не подписывает ответы."""

    def __init__(self) -> None:
        self.prices = {"SBER": 300.0, "GAZP": 125.0}
        self.transactions: list[dict] = []
        self.first_day = 21
        self.delay = 0.0
        self.reject: str | None = None
        self.answer_transactions = True
        self.trades: list[dict] = []
        self.depo_limits: list[dict] = []
        self._requests, self._events = self._listen_pair()
        self.port = self._requests.getsockname()[1]
        for sock, handler in ((self._requests, self._serve), (self._events, self._idle)):
            threading.Thread(target=self._accept, args=(sock, handler), daemon=True).start()

    @staticmethod
    def _listen_pair() -> tuple[socket.socket, socket.socket]:
        """quik_python ждёт события на соседнем порту, поэтому нужны два подряд."""
        for _ in range(50):
            first = socket.create_server(("127.0.0.1", 0))
            try:
                return first, socket.create_server(("127.0.0.1", first.getsockname()[1] + 1))
            except OSError:
                first.close()
        raise RuntimeError("нет двух свободных портов подряд")

    @staticmethod
    def _accept(server: socket.socket, handler) -> None:
        while True:
            conn, _ = server.accept()
            threading.Thread(target=handler, args=(conn,), daemon=True).start()

    @staticmethod
    def _idle(conn: socket.socket) -> None:
        while conn.recv(1024):
            pass

    def _serve(self, conn: socket.socket) -> None:
        try:
            for line in conn.makefile("r", encoding="cp1251"):
                request = json.loads(line)
                time.sleep(self.delay)
                response = self._answer(request["cmd"], request["data"])
                if response is not None:
                    reply = {"id": request["id"], "cmd": request["cmd"], **response}
                    conn.sendall((json.dumps(reply) + "\n").encode("cp1251"))
        except OSError:
            pass

    def _answer(self, cmd: str, data) -> dict | None:
        if cmd == "sendTransaction":
            self.transactions.append(data)
            if not self.answer_transactions:
                return None
            return {"lua_error": self.reject} if self.reject else {"data": True}
        if cmd == "getSecurityInfo":
            sec = data.split("|")[1]
            return {"data": {"sec_code": sec, "class_code": "TQBR", "lot_size": 10}} if sec in self.prices else {}
        if cmd == "get_candles_from_data_source":
            _, sec, interval, _, count = data.split("|")
            return {"data": [self._candle(sec, int(interval), n) for n in range(min(int(count), 3))]}
        if cmd == "get_trades":
            return {"data": [t for t in self.trades if t["sec_code"] == data.split("|")[1]]}
        if cmd == "get_depo_limits":
            return {"data": [row for row in self.depo_limits if row["sec_code"] == data]}
        return {"data": "C:/QUIK"}

    def _candle(self, sec: str, interval: int, n: int) -> dict:
        price = self.prices[sec]
        return {
            "open": price, "high": price, "low": price, "close": price, "volume": 1,
            "sec": sec, "class": "TQBR", "interval": interval,
            "datetime": {"year": 2026, "month": 12, "day": self.first_day + n, "hour": 10, "min": 5, "sec": 0, "ms": 0},
        }
