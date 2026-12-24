import './style.css';
import {
  type Chart,
  type DataFeed,
  type SymbolInfo,
  type SymbolSession,
  type TimeFrame,
} from '@tradecanvas/chart';
import { ChartWidget } from '@tradecanvas/chart/widget';
import { registerWidgetLocales } from '@tradecanvas/chart/widget/locales';
import { createMoexFeed, moexSymbols, type MoexFeed } from './moexFeed';
import { bridgeFetch } from './bridge';
import { loadDailyBars } from './sampleData';
import { createUdfFeed } from './udf';

// Учебные данные: показываются, только когда в .env.local нет VITE_BRIDGE_TOKEN.
const SAMPLE_CSV = `${import.meta.env.BASE_URL}sample-daily.csv`;
const SAMPLE_SYMBOL = 'DEMO';

const container = document.getElementById('chart');
if (!container) throw new Error('index.html needs an element with id="chart"');

registerWidgetLocales();

// Часы торгов Мосбиржи в её времени: по ним панель бумаги пишет «открыто» или «закрыто».
const MOEX_SESSIONS: SymbolSession[] = [
  { start: '06:50', end: '09:50', days: [1, 2, 3, 4, 5] },
  { start: '10:00', end: '18:40', days: [1, 2, 3, 4, 5] },
  { start: '19:00', end: '23:50', days: [1, 2, 3, 4, 5] },
];

interface StockEntry {
  ticker: string;
  name: string;
}

// Полный список бумаг TQBR с MOEX: он наполняет поиск и подписи в панели бумаги.
// Свечи, котировки, сделки и заявки при этом идут через мост, то есть из QUIK.
let allStocks: StockEntry[] = [];

const STOCK_LIST_KEY = 'moex_stock_list_v2';
const DAY_MS = 24 * 60 * 60 * 1000;
const MOEX_TIMEOUT_MS = 5000;

async function fetchStocksFromMoex(): Promise<StockEntry[]> {
  const url =
    'https://iss.moex.com/iss/engines/stock/markets/shares/boards/TQBR/securities.json?iss.meta=off';
  // Без таймаута зависший MOEX держал бы график пустым: он ждёт этот список.
  const response = await fetch(url, { signal: AbortSignal.timeout(MOEX_TIMEOUT_MS) });
  if (!response.ok) throw new Error(`MOEX ответил HTTP ${response.status}`);
  const data = await response.json();
  const columns: string[] = data.securities.columns;
  const tickerAt = columns.indexOf('SECID');
  const nameAt = columns.indexOf('SHORTNAME');
  return (data.securities.data as unknown[][])
    .map((row) => ({
      ticker: String(row[tickerAt] ?? ''),
      name: String(row[nameAt] ?? row[tickerAt] ?? ''),
    }))
    .filter(({ ticker }) => ticker)
    .sort((a, b) => a.ticker.localeCompare(b.ticker));
}

async function loadStockList(): Promise<void> {
  try {
    const raw = localStorage.getItem(STOCK_LIST_KEY);
    if (raw) {
      const cached = JSON.parse(raw) as { timestamp?: number; data?: StockEntry[] };
      const fresh = cached.timestamp && Date.now() - cached.timestamp < DAY_MS;
      if (fresh && Array.isArray(cached.data) && cached.data.length > 50) {
        allStocks = cached.data;
        return;
      }
    }
  } catch {
    // Кэш нечитаем: список просто загрузим заново.
  }

  try {
    const stocks = await fetchStocksFromMoex();
    allStocks = stocks;
    try {
      localStorage.setItem(STOCK_LIST_KEY, JSON.stringify({ timestamp: Date.now(), data: stocks }));
    } catch {
      // Нет места в localStorage: обойдёмся без кэша.
    }
  } catch (error) {
    // Список не критичен: набрать любой тикер можно и руками, проверит его QUIK.
    console.warn('Список бумаг с MOEX не загрузился:', error);
    allStocks = moexSymbols().map(({ symbol, description }) => ({
      ticker: symbol,
      name: description ?? symbol,
    }));
  }
}

const logoUrl = (ticker: string): string => `${import.meta.env.BASE_URL}logos/${ticker}.svg`;

/** Что график знает о бумаге: подпись из списка MOEX, часы торгов и логотип. */
function symbolInfoFor(ticker: string): SymbolInfo {
  const stock = allStocks.find(({ ticker: symbol }) => symbol === ticker);
  return {
    symbol: ticker,
    description: stock?.name ?? ticker,
    exchange: 'MOEX',
    type: 'stock',
    currency: 'RUB',
    pricePrecision: 2,
    timeZone: 'Europe/Moscow',
    sessions: MOEX_SESSIONS,
    logo: logoUrl(ticker),
  };
}

const quik: MoexFeed | null = import.meta.env.VITE_BRIDGE_TOKEN ? createMoexFeed(symbolInfoFor) : null;
// 12M библиотека строит сама из дневных свечей.
const QUIK_TIMEFRAMES: TimeFrame[] = ['15m', '1h', '4h', '1d', '1w', '1M', '12M'];

// Свой сервер UDF: включается, когда задан VITE_UDF_URL, а моста нет.
const udfUrl = import.meta.env.VITE_UDF_URL;
const udf: DataFeed | null = !quik && udfUrl ? await createUdfFeed(udfUrl) : null;

/** Правила учебной бумаги: зона, часы торгов, центы. */
function setUpSampleSymbol(chart: Chart): void {
  chart.setSymbolInfo({
    symbol: SAMPLE_SYMBOL,
    description: 'Demo Corp (учебные данные)',
    exchange: 'NYSE',
    type: 'stock',
    currency: 'USD',
    pricePrecision: 2,
    timeZone: 'America/New_York',
    sessions: [{ start: '09:30', end: '16:00', days: [1, 2, 3, 4, 5] }],
  });
  chart.setSymbolName(SAMPLE_SYMBOL);
}

/** Список для поиска: сначала полный с MOEX, пока его нет - известные бумаги. */
function knownSymbols(): SymbolInfo[] {
  if (!allStocks.length) return moexSymbols();
  return allStocks.map(({ ticker, name }) => ({
    symbol: ticker,
    description: name,
    type: 'stock',
    exchange: 'MOEX',
    timeZone: 'Europe/Moscow',
    logo: logoUrl(ticker),
  }));
}

let currentSymbol = import.meta.env.VITE_BRIDGE_SYMBOL ?? 'SBER';

// ---- Заявки в QUIK ----
// Пока кнопки торговли не подключены к /trade, они ничего не отправляют. Здесь подключены:
// каждая заявка уходит в мост, а мост - в QUIK, после подтверждения в окне браузера.

let orderInFlight = false;

interface OrderRequest {
  action: 'buy' | 'sell';
  ticker: string;
  type: 'market' | 'limit';
  quantity: number;
  price: number;
}

async function sendOrder(order: OrderRequest): Promise<void> {
  if (orderInFlight) {
    alert('Предыдущая заявка ещё отправляется: дождитесь ответа моста.');
    return;
  }
  orderInFlight = true;
  try {
    const response = await bridgeFetch('/trade', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(order),
    });
    const result = (await response.json().catch(() => null)) as { message?: string } | null;
    if (response.ok) {
      widget.toast(result?.message ?? 'Заявка отправлена в QUIK', 'info');
      return;
    }
    // 504 со статусом unknown значит: заявка могла уйти, повторять её нельзя.
    alert(`Заявка не отправлена.\n\n${result?.message ?? `Мост ответил HTTP ${response.status}`}`);
  } catch (error) {
    alert(
      `Мост не отвечает, заявка не ушла.\n\n${error instanceof Error ? error.message : String(error)}`,
    );
  } finally {
    orderInFlight = false;
  }
}

const widget = new ChartWidget(container, {
  theme: 'dark',
  timeframe: '1d',
  timeframes: quik ? QUIK_TIMEFRAMES : ['1d', '1w', '1M'],
  locale: 'ru',
  persistSettings: true,
  ui: { sizes: { icon: 32 } },
  // Кнопки торговли отправляют заявки в QUIK через мост.
  trading: Boolean(quik),
  // Часы торгов приходят из описания бумаги выше, поэтому панель не пишет про круглосуточные торги.
  symbolInfo: true,
  ...(quik
    ? { feed: quik, symbol: currentSymbol, symbols: knownSymbols() }
    : udf
      ? { feed: udf, symbol: import.meta.env.VITE_UDF_SYMBOL ?? 'AAPL' }
      : {
          symbol: SAMPLE_SYMBOL,
          symbols: [
            { symbol: SAMPLE_SYMBOL, description: 'Demo Corp (учебные данные)', type: 'stock', exchange: 'NYSE' },
          ],
        }),
  watchlist: {
    persist: true,
    lists: [{ id: 'favorites', name: 'Избранное', symbols: ['SBER', 'GAZP', 'LKOH'] }],
  },
  onReady: (chart, w) => {
    if (!quik) {
      if (!udf) setUpSampleSymbol(chart);
      chart.addIndicator('sma', { period: 50 });
      chart.addIndicator('sma', { period: 200 });
      chart.addIndicator('macd', {});
      if (window.innerWidth >= 1024) w.openPanel('symbolInfo');
      return;
    }

    // Бумаги из QUIK: подпись, часы торгов и логотип.
    chart.setSymbolInfo(symbolInfoFor(currentSymbol));
    chart.addIndicator('sma', { period: 50 });
    chart.addIndicator('sma', { period: 200 });
    chart.addIndicator('candlepatterns', {
      trendPeriod: 14,
      reversal: 1,
      continuation: 1,
      indecision: 0,
    });
    chart.addIndicator('volumeProfile', { rows: 24 });
    w.openPanel('watchlist');

    chart.on('symbolChange', (event) => {
      currentSymbol = event.payload.symbol;
      chart.setSymbolInfo(symbolInfoFor(currentSymbol));
      // Сделки и позиции прежней бумаги на новом графике не нужны.
      chart.clearFills();
      seenFills.clear();
    });

    chart.on('orderPlace', (event) => {
      const order = event.payload;
      if (order.type !== 'market' && order.type !== 'limit') {
        alert('Мост отправляет только рыночные и лимитные заявки. Стоп-заявки выставляйте в QUIK.');
        return;
      }
      if (order.stopLoss || order.takeProfit) {
        alert(
          'Заявка не отправлена: стоп-лосс и тейк-профит мост не поддерживает.\n' +
            'Уберите их в форме или выставьте отдельной заявкой в QUIK.',
        );
        return;
      }
      const quantity = Math.round(order.quantity ?? 0);
      if (!Number.isInteger(quantity) || quantity <= 0) {
        alert('В форме не указано количество лотов.');
        return;
      }
      if (order.type === 'limit' && !(Number.isFinite(order.price) && order.price > 0)) {
        alert('У лимитной заявки не указана цена.');
        return;
      }
      const side = order.side === 'buy' ? 'Купить' : 'Продать';
      const price = order.type === 'limit' ? `по цене ${order.price}` : 'по рынку';
      if (!confirm(`${side} ${quantity} лот. ${currentSymbol} ${price}?\n\nЗаявка уйдёт в QUIK.`)) return;
      void sendOrder({
        action: order.side,
        ticker: currentSymbol,
        type: order.type,
        quantity,
        price: order.type === 'limit' ? order.price : 0,
      });
    });

    let polling = false;
    setInterval(async () => {
      if (polling) return;
      polling = true;
      try {
        const fills = await quik.getFills(currentSymbol);
        for (const fill of fills) {
          const key = `${fill.symbol}:${fill.id}`;
          if (seenFills.has(key)) continue;
          seenFills.add(key);
          chart.addFill({
            orderId: fill.orderId,
            side: fill.side,
            price: fill.price,
            quantity: fill.quantity,
            time: fill.time,
          });
        }
        const positions = await quik.getPositions(currentSymbol);
        chart.setPositions(
          positions.map(({ id, side, entryPrice, quantity, stopLoss, takeProfit }) => ({
            id,
            side,
            entryPrice,
            quantity,
            stopLoss: stopLoss ?? undefined,
            takeProfit: takeProfit ?? undefined,
          })),
        );
      } catch (error) {
        console.warn('Сделки и позиции не обновились:', error);
      } finally {
        polling = false;
      }
    }, 5000);
  },
});

// Уже показанные сделки: мост отдаёт весь список каждый раз, отмечать их повторно не нужно.
const seenFills = new Set<string>();

// Полный список бумаг догружаем после старта: пока его нет, поиск работает по известным.
void loadStockList().then(() => {
  if (!quik) return;
  widget.setSymbols(knownSymbols());
  widget.getChart().setSymbolInfo(symbolInfoFor(currentSymbol));
});

// Даты, часы и время свечей - в часовом поясе биржи (для QUIK это Москва).
widget.setSettings({ timezone: 'exchange' });

if (!quik && !udf) {
  try {
    widget.setData(await loadDailyBars(SAMPLE_CSV));
    widget.toast('Учебные данные, не котировки: в .env.local не задан VITE_BRIDGE_TOKEN');
  } catch (error) {
    widget.toast(error instanceof Error ? error.message : 'Не удалось загрузить учебные данные', 'error');
  }
}

// Vite hot reload: старый виджет убираем, иначе их станет два.
import.meta.hot?.dispose(() => widget.destroy());
