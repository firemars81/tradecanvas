import type { DataFeed, OHLCBar, SymbolInfo, TimeFrame } from '@tradecanvas/chart';

export const API_BASE = (import.meta.env.VITE_API_URL || 'http://localhost:5000').replace(/\/$/, '');
const WS_URL = import.meta.env.VITE_WS_URL || 'ws://localhost:5000/ws';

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
  quantity: number;
  stopLoss: number | null;
  takeProfit: number | null;
}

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
  return '24';
}

export function createMoexFeed(
  resolveSymbolInfo?: (symbol: string) => SymbolInfo | null,
): MoexFeed {
  return {
    name: 'QUIK Feed',
    supportedTimeframes: SUPPORTED_TIMEFRAMES,
    pagesBack: false,

    resolveSymbol: async (symbol) => {
      return resolveSymbolInfo ? resolveSymbolInfo(symbol) : null;
    },

    getBars: async ({ symbol, timeframe, countBack, before, signal }) => {
      // Бэкенд отдаёт только последние свечи без пагинации вглубь
      if (before !== undefined && before !== null) {
        return [];
      }

      const interval = getQuikInterval(timeframe);
      const count = countBack ?? 500;
      const url = `${API_BASE}/history?symbol=${encodeURIComponent(symbol)}&interval=${encodeURIComponent(interval)}&count=${count}`;

      try {
        const res = await fetch(url, { signal });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        if (!Array.isArray(data)) throw new Error('Неверный формат истории');

        const bars: OHLCBar[] = data.map((b: any) => ({
          time: b.time,
          open: b.open,
          high: b.high,
          low: b.low,
          close: b.close,
          volume: b.volume,
        }));
        console.log(`[QUIK] История ${symbol} (${timeframe}): ${bars.length} свечей`);
        return bars;
      } catch (error: any) {
        if (error?.name === 'AbortError') return [];
        console.error(`[QUIK] Ошибка истории ${symbol}:`, error);
        return [];
      }
    },

    subscribeBars: ({ symbol, timeframe }, on) => {
      const normalizedSymbol = symbol.trim().toUpperCase();
      const interval = getQuikInterval(timeframe);
      const socket = new WebSocket(WS_URL);
      let closedByClient = false;

      socket.onopen = () => {
        if (closedByClient) {
          socket.close();
          return;
        }
        on.connection?.('connected');
        socket.send(JSON.stringify({ type: 'subscribe', symbol: normalizedSymbol, interval }));
        console.log(`[WS] Подписка: ${normalizedSymbol} (${timeframe})`);
      };

      socket.onmessage = (event) => {
        if (closedByClient) return;
        try {
          const msg = JSON.parse(event.data);
          if (msg.type === 'bar' && msg.data && msg.symbol === normalizedSymbol && msg.interval === interval) {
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
          on.error?.(new Error('Ошибка WebSocket соединения с bridge.py'));
        }
      };

      socket.onclose = () => {
        if (!closedByClient) {
          // Сообщаем библиотеке для запуска встроенного автопереподключения
          on.connection?.('disconnected');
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
          const res = await fetch(`${API_BASE}/quotes?symbols=${query}`, { signal: controller.signal });
          if (!res.ok) return;
          const data = await res.json();
          if (!disposed && Array.isArray(data)) {
            onQuotes(data);
          }
        } catch (e: any) {
          if (e?.name !== 'AbortError') {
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

    getFills: async (symbol) => {
      try {
        const res = await fetch(`${API_BASE}/fills?symbol=${encodeURIComponent(symbol)}`);
        if (!res.ok) return [];
        const data = await res.json();
        return Array.isArray(data) ? data : [];
      } catch (e) {
        console.warn('[QUIK] Ошибка получения сделок:', e);
        return [];
      }
    },

    getPositions: async (symbol) => {
      try {
        const res = await fetch(`${API_BASE}/positions?symbol=${encodeURIComponent(symbol)}`);
        if (!res.ok) return [];
        const data = await res.json();
        return Array.isArray(data) ? data : [];
      } catch (e) {
        console.warn('[QUIK] Ошибка получения позиций:', e);
        return [];
      }
    },
  };
}