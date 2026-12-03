import { fileURLToPath } from 'node:url';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],
  resolve: {
    alias: [
      { find: /^events$/, replacement: fileURLToPath(new URL('./src/shims/events.ts', import.meta.url)) },
      // paper-full bundles PaperScript/acorn, which needs eval (blocked by the CSP); Ketcher uses paper-core only
      { find: /^paper$/, replacement: 'paper/dist/paper-core.js' },
    ],
  },
  clearScreen: false,
  server: { port: 5173, strictPort: true },
  build: {
    target: 'es2022',
    // the self-test bundle never overwrites the release bundle
    outDir: process.env.VITE_SELFTEST === '1' ? 'dist-selftest' : 'dist',
    sourcemap: false,
    chunkSizeWarningLimit: 40000,
    // ketcher-core ESM still calls require("raphael")
    commonjsOptions: { transformMixedEsModules: true },
  },
});
