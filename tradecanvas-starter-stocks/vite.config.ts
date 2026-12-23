import { defineConfig } from 'vite';

export default defineConfig({
  // Relative asset paths, so the build works from any folder,
  // GitHub Pages' https://<user>.github.io/<repo>/ included.
  base: './',
  // Мост принимает запросы только с http://localhost:5173: на другом порту он ответит 403.
  server: { port: 5173, strictPort: true },
  preview: { port: 5173, strictPort: true },
  build: {
    // The chart and its trading UI are one module of about 1.5 MB (400 kB
    // gzipped); its dialogs already load on first use. Silence the 500 kB warning.
    chunkSizeWarningLimit: 2000,
  },
});
