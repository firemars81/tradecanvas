/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Токен моста, тот же, что BRIDGE_TOKEN в .env рядом с bridge.py. Без него показываются учебные данные. */
  readonly VITE_BRIDGE_TOKEN?: string;
  /** Адрес моста, по умолчанию http://127.0.0.1:5000. */
  readonly VITE_BRIDGE_URL?: string;
  /** Бумага при открытии, по умолчанию SBER. */
  readonly VITE_BRIDGE_SYMBOL?: string;
  /** The address of a UDF server. When set, the chart reads it instead of the sample CSV. */
  readonly VITE_UDF_URL?: string;
  /** The symbol to open on that server (default AAPL). */
  readonly VITE_UDF_SYMBOL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
