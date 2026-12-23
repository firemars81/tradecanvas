// Все запросы к мосту (bridge.py) идут через этот файл: он добавляет токен и разбирает ошибки.
// Токен и адрес задаются в .env.local: VITE_BRIDGE_TOKEN и VITE_BRIDGE_URL.
export const API_BASE: string = (import.meta.env.VITE_BRIDGE_URL || 'http://127.0.0.1:5000').replace(/\/$/, '');
const BRIDGE_TOKEN: string = import.meta.env.VITE_BRIDGE_TOKEN || '';

export function bridgeFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  headers.set('X-Bridge-Token', BRIDGE_TOKEN);
  return fetch(API_BASE + path, { ...init, headers });
}

/** Ответ моста на чтение данных. При сбое - ошибка с понятным текстом, а не пустой список. */
export async function bridgeGet<T>(path: string, signal?: AbortSignal): Promise<T> {
  let response: Response;
  try {
    response = await bridgeFetch(path, { signal });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new Error('Мост не отвечает. Проверьте, что bridge.py запущен');
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) throw new Error(body?.message ?? `Мост ответил HTTP ${response.status}`);
  return body as T;
}

export function bridgeSocket(): WebSocket {
  // Браузер не умеет добавлять заголовки к WebSocket, поэтому токен идёт в адресе
  return new WebSocket(`${API_BASE.replace(/^http/, 'ws')}/ws?token=${encodeURIComponent(BRIDGE_TOKEN)}`);
}
