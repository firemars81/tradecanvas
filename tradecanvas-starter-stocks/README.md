# TradeCanvas starter: stock chart

A daily stock chart built with [TradeCanvas](https://github.com/bonguynvan/tradecanvas)
(`@tradecanvas/chart`). It loads daily bars from a CSV file, gives them to the full
`ChartWidget` with NYSE's time zone and trading hours, and shows volume, SMA 50, SMA 200
and MACD in the light theme. Weekly and monthly bars are built from the daily ones.

> **The prices are sample data, not real prices.** `public/sample-daily.csv` holds
> synthetic bars for a made-up ticker, `DEMO`, made by a seeded random walk
> (`scripts/generate-sample-data.mjs`). Do not read anything into them.


Live: https://tradecanvas.dev/starters/stocks/

![The stock chart: DEMO on daily candles with SMA 50, SMA 200, volume and MACD](docs/screenshot.png)

## График из QUIK

Свечи приходят из терминала QUIK через мост `bridge.py`
(`../mcp_over_quik/mcp_over_webquik-main`). Как запустить мост, написано в README рядом с ним.

1. Создайте файл `.env.local` в этой папке. Токен тот же, что `BRIDGE_TOKEN` в `.env` моста:

   ```
   VITE_BRIDGE_TOKEN=...
   ```

2. Выполните `npm install`, затем `npm run dev`.
3. Откройте `http://localhost:5173`. По адресу `http://127.0.0.1:5173` мост ответит 403.

Необязательно: `VITE_BRIDGE_SYMBOL` (бумага при открытии, по умолчанию `SBER`) и
`VITE_BRIDGE_URL` (по умолчанию `http://127.0.0.1:5000`).

Без `VITE_BRIDGE_TOKEN` страница показывает учебные данные `DEMO`.

- `src/bridge.ts`: запросы к мосту с токеном. Новые запросы делайте через `bridgeGet` и `bridgeFetch`.
- `src/moexFeed.ts`: свечи, котировки, сделки и позиции для графика. Список бумаг в поиске: `SHARES`.
- Кнопки торговли выключены (`trading: false` в `src/main.ts`): сами по себе они ничего не отправляют в QUIK.
- Не публикуйте папку `dist`, собранную с `VITE_BRIDGE_TOKEN`: токен попадает в файлы сайта.
- `download_logos.py` скачивает недостающие логотипы: `pip install requests`, затем `python download_logos.py`.

## Run it

```bash
npm install
npm run dev
```

Then open the address Vite prints (http://localhost:5173). Other scripts:

| Script | What it does |
|---|---|
| `npm run build` | Type-checks, then builds the site into `dist/` |
| `npm run preview` | Serves `dist/` locally |
| `npm run typecheck` | Type-checks only |
| `npm run sample-data` | Writes `public/sample-daily.csv` again (the same file every time) |

Or try it without installing anything:
[Open in StackBlitz](https://stackblitz.com/github/bonguynvan/tradecanvas-starter-stocks)

## What is in it

- `src/main.ts` creates the widget, sets the NYSE market (`MARKET_NYSE`), the symbol's
  zone and regular hours (09:30 to 16:00 New York time, Monday to Friday), adds the
  indicators and gives the widget the bars with `widget.setData(bars)`.
- `src/sampleData.ts` reads the CSV (`date,open,high,low,close,volume`; lines starting
  with `#` are comments) and stamps each day at midnight New York time.
- `src/udf.ts` makes the UDF feed described below.
- `.github/workflows/pages.yml` publishes your copy on GitHub Pages on every push to `main`
  (turn it on once under Settings > Pages > Source: GitHub Actions).

## Use your own data

**Your own CSV or JSON.** Replace `public/sample-daily.csv` with your file, or load bars
from your API and pass them to `widget.setData(bars)`. Bars are
`{ time, open, high, low, close, volume }`, oldest first, `time` in milliseconds.

**A UDF server.** If your backend speaks the UDF protocol (`/config`, `/symbols`,
`/history`, with `/search` and `/quotes` if it has them), point the starter at it:

```bash
# .env.local (not committed)
VITE_UDF_URL=https://your-server.example.com/udf
VITE_UDF_SYMBOL=AAPL
```

Restart `npm run dev`. The widget then reads bars from that server through `udfFeed({ url })`
instead of the CSV, and asks it for new bars every 10 seconds. The server must allow
requests from the page's origin (CORS).

A datafeed written for TradingView's charting library (its JS API) works the same way:
`feed: feedFromJsApi(datafeed)`, then `await feed.ready()` before making the widget. See
[Moving from TradingView](https://tradecanvas.dev/docs/from-tradingview/).

**Any other backend.** Pass `feed:` a `DataFeed` (an object with `getBars` for history and
`subscribeBars` for live bars), or `adapter:` an adapter. See
[Real-time data](https://tradecanvas.dev/docs/realtime/) for the `DataFeed` contract,
`PollingAdapter` (REST) and `WebSocketAdapter`.

## Where to go next

- [Getting started](https://tradecanvas.dev/docs/getting-started/): the widget, the bare
  `Chart`, and the React, Vue and Svelte components
- [TradeCanvas on GitHub](https://github.com/bonguynvan/tradecanvas): source, issues and
  the changelog

## License

MIT. See [LICENSE](LICENSE). The sample data is synthetic and carries no rights of its own.
