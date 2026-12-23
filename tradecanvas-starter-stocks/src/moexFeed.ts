import type { DataFeed, OHLCBar, Quote, SymbolInfo, TimeFrame } from '@tradecanvas/chart';
import { bridgeGet, bridgeSocket } from './bridge';

export { API_BASE } from './bridge';

export interface MoexFill {
  id: string;
  orderId: string;
  symbol: string;
  side: 'buy' | 'sell';
  price: number;
  quantity: number;
  time: number;
}

export interface MoexPosition {
  id: string;
  symbol: string;
  side: 'buy' | 'sell';
  entryPrice: number;
  /** В лотах, как и в заявках. */
  quantity: number;
  /** В штуках: прибыль считается по ним. */
  shares: number;
  lotSize: number;
  stopLoss: number | null;
  takeProfit: number | null;
}

/** При сбое getFills и getPositions возвращают ошибку: пустой список означает, что сделок или позиции нет. */
export interface MoexFeed extends DataFeed {
  getFills: (symbol: string) => Promise<MoexFill[]>;
  getPositions: (symbol: string) => Promise<MoexPosition[]>;
}

// Остальные ТФ (например, 12M) библиотека строит автоматически из этих
const SUPPORTED_TIMEFRAMES: TimeFrame[] = [
  '1m', '5m', '10m', '15m', '1h', '4h', '1d', '1w', '1M',
];

function getQuikInterval(tf: string): string {
  // '1M' (месяц) проверяем ДО toLowerCase(), иначе превратится в '1m' (минута)
  if (tf === '1M' || tf === 'M') return '31';

  const t = tf.toLowerCase();
  if (t === '1m') return '1';
  if (t === '5m') return '5';
  if (t === '10m') return '10';
  if (t === '15m') return '15';
  if (t === '1h' || t === '60m') return '60';
  if (t === '4h' || t === '240m') return '240';
  if (t === '1d' || t === 'd') return '24';
  if (t === '1w' || t === 'w') return '7';
  throw new Error(`Таймфрейм ${tf} не поддерживается`);
}

/** Бумаги в списке поиска. Любой другой тикер можно набрать в поиске целиком. */
const SHARES: Record<string, string> = {
  SBER: 'Сбербанк',
  GAZP: 'Газпром',
  LKOH: 'ЛУКОЙЛ',
  ROSN: 'Роснефть',
  NVTK: 'НОВАТЭК',
  VTBR: 'ВТБ',
  PLZL: 'Полюс',
  MGNT: 'Магнит',
  AFLT: 'Аэрофлот',
  NLMK: 'НЛМК',
};

function moexSymbolInfo(symbol: string): SymbolInfo {
  const known = Object.hasOwn(SHARES, symbol);
  return {
    symbol,
    description: known ? SHARES[symbol] : symbol,
    exchange: 'MOEX',
    type: 'stock',
    currency: 'RUB',
    timeZone: 'Europe/Moscow',
    ...(known && { logo: `${import.meta.env.BASE_URL}logos/${symbol}.svg` }),
  };
}

export function moexSymbols(): SymbolInfo[] {
  return Object.keys(SHARES).map(moexSymbolInfo);
}

export function createMoexFeed(
  resolveSymbolInfo: (symbol: string) => SymbolInfo | null = moexSymbolInfo,
): MoexFeed {
  return {
    name: 'QUIK Feed',
    supportedTimeframes: SUPPORTED_TIMEFRAMES,
    pagesBack: false,

    resolveSymbol: async (symbol) => {
      return resolveSymbolInfo(symbol);
    },

    searchSymbols: async (text) => {
      const ticker = text.trim().toUpperCase();
      const found = moexSymbols().filter(
        ({ symbol, description }) => symbol.includes(ticker) || description?.toUpperCase().includes(ticker),
      );
      // Полного списка бумаг у моста нет: набранный тикер предлагаем как есть, проверит его QUIK
      const isNew = /^[A-Z0-9]+$/.test(ticker) && !Object.hasOwn(SHARES, ticker);
      return isNew ? [...found, moexSymbolInfo(ticker)] : found;
    },

    getBars: async ({ symbol, timeframe, countBack, before, signal }) => {
      // Бэкенд отдаёт только последние свечи без пагинации вглубь
      if (before !== undefined && before !== null) {
        return [];
      }

      const interval = getQuikInterval(timeframe);
      const query = `symbol=${encodeURIComponent(symbol)}&interval=${interval}&count=${countBack ?? 500}`;
      const bars = await bridgeGet<OHLCBar[]>(`/history?${query}`, signal);
      if (!Array.isArray(bars)) throw new Error('Неверный формат истории');
      return bars;
    },

    subscribeBars: ({ symbol, timeframe }, on) => {
      const normalizedSymbol = symbol.trim().toUpperCase();
      const interval = getQuikInterval(timeframe);
      const socket = bridgeSocket();
      let closedByClient = false;

      socket.onopen = () => {
        if (closedByClient) {
          socket.close();
          return;
        }
        on.connection('connected');
        socket.send(JSON.stringify({ type: 'subscribe', symbol: normalizedSymbol, interval }));
        console.log(`[WS] Подписка: ${normalizedSymbol} (${timeframe})`);
      };

      socket.onmessage = (event) => {
        if (closedByClient) return;
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === 'error') {
            on.error(msg.message);
          } else if (msg.type === 'bar' && msg.data && msg.symbol === normalizedSymbol && msg.interval === interval) {
            on.bar(
              {
                time: msg.data.time,
                open: msg.data.open,
                high: msg.data.high,
                low: msg.data.low,
                close: msg.data.close,
                volume: msg.data.volume,
              },
              Boolean(msg.closed),
            );
          }
        } catch (e) {
          console.warn('[WS] Ошибка разбора сообщения:', e);
        }
      };

      socket.onerror = () => {
        if (!closedByClient) {
          on.error('Нет соединения с bridge.py');
        }
      };

      socket.onclose = () => {
        if (!closedByClient) {
          // Сообщаем библиотеке для запуска встроенного автопереподключения
          on.connection('disconnected');
        }
      };

      return () => {
        closedByClient = true;
        if (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING) {
          socket.close();
        }
      };
    },

    subscribeQuotes: (symbols, onQuotes) => {
      if (!symbols.length) return () => {};

      let disposed = false;
      let inFlight = false;
      const controller = new AbortController();

      const fetchOnce = async () => {
        if (disposed || inFlight) return;
        inFlight = true;
        try {
          const query = symbols.map((s) => encodeURIComponent(s)).join(',');
          const data = await bridgeGet<Quote[]>(`/quotes?symbols=${query}`, controller.signal);
          if (!disposed && Array.isArray(data)) {
            onQuotes(data);
          }
        } catch (e) {
          if (!disposed) {
            console.warn('[QUIK] Ошибка опроса котировок:', e);
          }
        } finally {
          inFlight = false;
        }
      };

      // Первый запрос сразу, без ожидания 5 секунд
      void fetchOnce();
      const timer = setInterval(fetchOnce, 5000);

      return () => {
        disposed = true;
        clearInterval(timer);
        controller.abort();
      };
    },

    getFills: (symbol) => bridgeGet<MoexFill[]>(`/fills?symbol=${encodeURIComponent(symbol)}`),

    getPositions: (symbol) => bridgeGet<MoexPosition[]>(`/positions?symbol=${encodeURIComponent(symbol)}`),
  };
}
