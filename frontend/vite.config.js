import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // Match the supervisor's IPv4 probe and fail instead of drifting ports.
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api/ws': {
        target: 'ws://127.0.0.1:8000',
        ws: true,
      },
      '/api': {
        target: 'http://127.0.0.1:8000',
        // NO ws here: this block proxies plain HTTP REST. With `ws: true`,
        // http-proxy treats the route as websocket-capable and hangs POST
        // requests that carry a body (GETs still pass), which made every
        // generator/manual/cache POST from the UI time out. The websocket
        // upgrade is handled by the more specific `/api/ws` block above.
        changeOrigin: true,
      },
    },
  },
  // Vitest config — convive con la config de vite normal
  test: {
    globals: true,                  // describe/it/expect sin imports
    environment: 'jsdom',           // DOM browser-like
    setupFiles: ['./src/test/setup.js'],
    include: ['src/**/*.{test,spec}.{js,jsx,ts,tsx}'],
    css: false,                     // no procesar CSS en tests
    forbidOnly: true,               // un .only colado hace fallar la suite (no pasa verde en CI)
  },
})
