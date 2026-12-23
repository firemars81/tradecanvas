/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** The address of a UDF server. When set, the chart reads it instead of the sample CSV. */
  readonly VITE_UDF_URL?: string;
  /** The symbol to open on that server (default AAPL). */
  readonly VITE_UDF_SYMBOL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
