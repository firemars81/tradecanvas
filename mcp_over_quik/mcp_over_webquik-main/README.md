# mcp-over-quik

MCP-сервер для торгового терминала **webQUIK** Сбербанка ([webquik.sberbank.ru](https://webquik.sberbank.ru/)).

Позволяет AI-агентам в Cursor подключаться к webQUIK по WebSocket-протоколу: смотреть портфель, котировки, заявки и выставлять ордера.

В репозитории две независимые части:

- **MCP-сервер** (`src/`): AI-агент работает с webQUIK Сбербанка.
- **Мост** (`bridge.py`): страница с графиком работает с терминалом QUIK на этом же компьютере.

Каждый пользователь получает **отдельную сессию** webQUIK. Логин и пароль задаются в настройках MCP-клиента, а не в чате.

## Требования

- Python 3.11+
- Брокерский счёт Сбербанка с доступом к webQUIK
- Логин — номер брокерского счёта (начинается с `4`)

## Установка

```bash
cd mcp_over_webquik-main
python3 -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e .
```

## Мост к QUIK (`bridge.py`)

1. `pip install -r requirements-bridge.txt`
2. Скопировать `.env.example` в `.env` и заполнить `BRIDGE_TOKEN`, `QUIK_ACCOUNT`, `QUIK_CLIENT_CODE`.
3. Запустить QUIK со скриптом QuikSharp, затем `python bridge.py`.
4. Страница с графиком запускается отдельно: `../../tradecanvas-starter-stocks/README.md`.

Каждый запрос должен содержать заголовок `X-Bridge-Token`, для `/ws` - параметр `?token=`.

| Адрес | Что возвращает |
|---|---|
| `GET /history?symbol=&interval=&count=` | Свечи. Интервалы: 1, 2, 3, 4, 5, 6, 10, 15, 20, 30, 60, 120, 240 минут, `24` день, `7` неделя, `31` или `1M` месяц |
| `GET /quotes?symbols=SBER,GAZP` | Последние цены. Бумаг без данных в ответе нет |
| `POST /trade` | `action` (buy, sell), `type` (market, limit), `ticker`, `quantity` в лотах, `price` для limit |
| `GET /fills?symbol=` | Сделки по счёту из `.env`, `quantity` в лотах |
| `GET /positions?symbol=` | Позиция: `quantity` в лотах, `shares` в штуках, `lotSize` |

Ответы `/trade`:

- `success`: QUIK принял заявку к отправке. Исполнение смотрите в таблице заявок.
- `error`: заявка не отправлена или отклонена, причина в `message`.
- `unknown` (код 504): ответа нет, заявка **могла уйти**. Не повторяйте её, пока не проверите таблицу заявок.

Стоп-лосс и тейк-профит мост не выставляет: заявка с ними отклоняется целиком.

## Настройка Cursor (локально, stdio)

```json
{
  "mcpServers": {
    "webquik": {
      "command": "/absolute/path/to/mcp_over_webquik-main/.venv/bin/mcp-over-quik",
      "env": {
        "WEBQUIK_LOGIN": "4XXXXXXXXXX",
        "WEBQUIK_PASSWORD": "...",
        "MAX_ORDER_LOTS": "10"
      }
    }
  }
}
```

Файл с паролем не добавляйте в git (`mcp.json` и `.mcp.json` уже в `.gitignore`).

## Свой сервер по HTTP

Через сервер проходят логины, пароли и заявки, поэтому подключайтесь только к своему.
Без токенов сервер не запустится. У каждого пользователя свой токен и своя сессия:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"   # создать токен
export MCP_TRANSPORT=streamable-http
export MCP_PUBLIC_URL=https://mcp.example.com
export MCP_AUTH_TOKENS="ivan:TOKEN1,olga:TOKEN2"
mcp-over-quik
```

По умолчанию сервер слушает только `127.0.0.1`. Для контейнера задайте `MCP_HOST=0.0.0.0` и поставьте впереди HTTPS.

Настройка клиента: [`static/claude/mcp.json`](static/claude/mcp.json) (Claude Code), [`static/claude/cursor-mcp.json`](static/claude/cursor-mcp.json) (Cursor). Личный токен берётся из переменной `WEBQUIK_MCP_TOKEN`.

Kubernetes:

```bash
kubectl -n infra create secret generic webquik-mcp-tokens --from-literal=tokens="ivan:TOKEN1"
KUBE_CONTEXT=my-cluster MCP_PUBLIC_HOST=mcp.example.com ./scripts/deploy-k8s.sh
```

## Установка расширения (.mcpb / .dxt)

One-click bundle для Claude Desktop и других MCPB-клиентов ([формат MCP Bundle](https://github.com/modelcontextprotocol/mcpb)):

```bash
./scripts/pack-mcpb.sh
```

Готовые файлы:

- [`dist/mcp-over-webquik.mcpb`](dist/mcp-over-webquik.mcpb) — текущая версия
- [`dist/mcp-over-webquik.dxt`](dist/mcp-over-webquik.dxt) — то же самое (legacy-имя)

Откройте `.mcpb` в Claude Desktop (двойной клик или перетаскивание), впишите логин и пароль в настройках расширения и вызовите `login`, затем при необходимости `submit_pin`.

Исходники манифеста: [`extension/manifest.json`](extension/manifest.json).

## Настройка Claude Code

Локальный сервер:

```bash
export WEBQUIK_LOGIN=4XXXXXXXXXX WEBQUIK_PASSWORD=...
./scripts/install-claude-code.sh
```

Свой сервер по HTTP:

```bash
MODE=remote WEBQUIK_MCP_URL=https://mcp.example.com/mcp ./scripts/install-claude-code.sh
```

Проверка: `claude mcp list` → `/mcp` в сессии Claude Code.

Инструкции для агента: [`.claude/CLAUDE.md`](.claude/CLAUDE.md)

## Инструменты (tools)

| Tool | Описание |
|------|----------|
| `login` | Вход в webQUIK |
| `submit_pin` | Ввод SMS/PIN-кода |
| `logout` | Выход и удаление сессии |
| `session_status` | Статус сессии текущего MCP-клиента |
| `webquik_list_classes` | Список классов инструментов |
| `webquik_search_securities` | Поиск бумаг |
| `webquik_get_portfolio` | Портфель |
| `webquik_get_orders` | Активные заявки |
| `webquik_get_trades` | Сделки |
| `webquik_get_limits` | Лимиты по деньгам и бумагам |
| `webquik_get_quotes` | Стакан котировок |
| `webquik_get_security_info` | Параметры инструмента |
| `webquik_send_order` | Выставить заявку |
| `webquik_cancel_order` | Снять заявку |

## Пример сценария

1. `login` - вход с данными из настроек (может вернуть `pin_required`)
2. `submit_pin` pin=`123456` — если нужен SMS-код
3. `webquik_search_securities` query=`SBER`
4. `webquik_get_quotes` class_code=`TQBR`, sec_code=`SBER`
5. `webquik_send_order` — лимитная или рыночная заявка
6. `logout` — завершить сессию

## Мультипользовательский режим

На одном MCP-сервере могут работать несколько пользователей. По HTTP сессия привязана к токену пользователя, локально (stdio) пользователь один. Сессия без обращений закрывается через 8 часов, при остановке сервера закрываются все.

## Протокол

Клиент подключается к `wss://webquik.sberbank.ru/quik` с subprotocol `dumb-increment-protocol` и обменивается JSON-сообщениями с полем `msgid` (как браузерный webQUIK 7.14).

## SSL / сертификаты

webquik.sberbank.ru использует корпоративный CA. Если подключение падает с `CERTIFICATE_VERIFY_FAILED`:

1. Положите CA-цепочку в `certs/sberca-chain.pem` или задайте `WEBQUIK_CA_BUNDLE`
2. Для локальной отладки: `WEBQUIK_SSL_VERIFY=false`

## Безопасность

- При локальном запуске пароль берётся из настроек и не попадает в чат. На общем HTTP-сервере пользователь передаёт его в `login`, и он виден поставщику ИИ
- `MAX_ORDER_LOTS` ограничивает размер одной заявки
- `status=unknown` означает, что заявка могла уйти: сначала проверьте заявки и сделки, потом повторяйте
- Торговые операции могут требовать SMS-подтверждение
- Используйте на свой риск; автор не несёт ответственности за торговые решения

## Тесты

```bash
pip install -e ".[test]" -r requirements-bridge.txt
python -m pytest
```

Тесты работают с имитациями webQUIK и QUIK, к настоящим не подключаются.

## Лицензия

MIT
