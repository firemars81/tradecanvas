import './style.css';
import { MARKET_NYSE, type Chart, type DataFeed, type TimeFrame } from '@tradecanvas/chart';
import { ChartWidget } from '@tradecanvas/chart/widget';
import { createMoexFeed, moexSymbols } from './moexFeed';
import { loadDailyBars } from './sampleData';
import { createUdfFeed } from './udf';

// The bundled sample: SYNTHETIC prices for a made-up ticker, not market data.
// `import.meta.env.BASE_URL` keeps the path right on GitHub Pages too.
const SAMPLE_CSV = `${import.meta.env.BASE_URL}sample-daily.csv`;
const SAMPLE_SYMBOL = 'DEMO';
// The symbol info panel takes room beside the chart: open it only on screens wide enough.
const WIDE_SCREEN_PX = 1024;

const container = document.getElementById('chart');
if (!container) throw new Error('index.html needs an element with id="chart"');

// График QUIK через bridge.py: включается, когда в .env.local задан VITE_BRIDGE_TOKEN.
const quik: DataFeed | null = import.meta.env.VITE_BRIDGE_TOKEN ? createMoexFeed() : null;
const QUIK_TIMEFRAMES: TimeFrame[] = ['1m', '5m', '10m', '15m', '1h', '4h', '1d', '1w', '1M'];

// Your own backend: set VITE_UDF_URL (in .env.local, say) and the chart reads
// that UDF server instead of the CSV. See the README.
const udfUrl = import.meta.env.VITE_UDF_URL;
const udf: DataFeed | null = !quik && udfUrl ? await createUdfFeed(udfUrl) : null;

/** NYSE's rules for the sample ticker: its zone, regular hours, cents. */
function setUpSampleSymbol(chart: Chart): void {
  chart.setMarket(MARKET_NYSE); // 0.01 steps; pre-market, regular and after-hours sessions
  chart.setSymbolInfo({
    symbol: SAMPLE_SYMBOL,
    description: 'Demo Corp (sample data)',
    exchange: 'NYSE',
    type: 'stock',
    currency: 'USD',
    pricePrecision: 2,
    timeZone: 'America/New_York',
    // Regular hours, Monday to Friday, in the zone above.
    sessions: [{ start: '09:30', end: '16:00', days: [1, 2, 3, 4, 5] }],
  });
  // The ticker at the start of the legend (a connected feed sets it by itself).
  chart.setSymbolName(SAMPLE_SYMBOL);
}

const widget = new ChartWidget(container, {
  theme: quik ? 'dark' : 'light',
  timeframe: '1d',
  // Bars given with setData are the base series: the widget builds weeks and months from them.
  timeframes: quik ? QUIK_TIMEFRAMES : ['1d', '1w', '1M'],
  // Кнопки торговли виджета никуда не отправляют заявки, пока к ним не подключён /trade моста.
  trading: false,
  // Часы торгов из QUIK не приходят, и панель написала бы, что бумага торгуется круглосуточно.
  symbolInfo: !quik,
  ...(quik
    ? { feed: quik, symbol: import.meta.env.VITE_BRIDGE_SYMBOL ?? 'SBER', symbols: moexSymbols() }
    : udf
    ? { feed: udf, symbol: import.meta.env.VITE_UDF_SYMBOL ?? 'AAPL' }
    : {
        symbol: SAMPLE_SYMBOL,
        symbols: [{ symbol: SAMPLE_SYMBOL, description: 'Demo Corp (sample data)', type: 'stock', exchange: 'NYSE' }],
      }),
  onReady: (chart, w) => {
    if (!quik && !udf) setUpSampleSymbol(chart);
    // Volume is on by default. Two moving averages on the price, MACD in a pane below.
    chart.addIndicator('sma', { period: 50 });
    chart.addIndicator('sma', { period: 200 });
    chart.addIndicator('macd', {});
    // Market status, the day's range and the trading hours.
    if (!quik && window.innerWidth >= WIDE_SCREEN_PX) w.openPanel('symbolInfo');
  },
});

// Dates, the clock and the hours in the exchange's time (Moscow for QUIK), wherever the viewer is.
widget.setSettings({ timezone: 'exchange' });

if (!quik && !udf) {
  try {
    widget.setData(await loadDailyBars(SAMPLE_CSV));
    widget.toast('Учебные данные, не котировки: в .env.local не задан VITE_BRIDGE_TOKEN');
  } catch (error) {
    widget.toast(error instanceof Error ? error.message : 'Could not load the sample data', 'error');
  }
}

// Vite hot reload: drop the old widget before the edited module makes a new one.
import.meta.hot?.dispose(() => widget.destroy());
