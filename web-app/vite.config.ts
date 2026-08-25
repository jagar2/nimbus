import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

// The companion process (uvicorn) serves the built bundle and the /ws endpoint on 8641.
// In dev we run Vite on its own port and proxy the socket through so `ws://<host>/ws`
// works unchanged in both environments.
export default defineConfig({
  plugins: [react()],
  server: {
    proxy: {
      '/ws': {
        target: 'ws://127.0.0.1:8641',
        ws: true,
        changeOrigin: true,
      },
      '/api': {
        target: 'http://127.0.0.1:8641',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: true,
  },
});
