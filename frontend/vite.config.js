import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// Data's private Lab contract must never be reachable through this browser proxy:
// Data's loopback check would see the proxy, not the browser. Normalize like the
// server would (percent-decoding, case, repeated slashes, dot segments).
export function isPrivateDataPath(url = '') {
  let path = url.split('?')[0]
  try {
    path = decodeURIComponent(path)
  } catch {
    return true
  }
  const segments = []
  for (const part of path.toLowerCase().split('/')) {
    if (part === '' || part === '.') continue
    if (part === '..') segments.pop()
    else segments.push(part)
  }
  return segments[0] === 'api' && segments[1] === 'data' && segments[2] === 'v1'
}

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    // Match the supervisor's IPv4 probe and fail instead of drifting ports.
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      ...(process.env.RTB_LAB_URL ? Object.fromEntries([
        '/api/cache', '/api/nautilus/backtest', '/api/nautilus/live',
        '/api/nautilus/fleet', '/api/robustness', '/api/campaigns',
      ].map(path => [path, { target: process.env.RTB_LAB_URL, changeOrigin: true }])) : {}),
      ...(process.env.RTB_LAB_URL ? {
        '/ws/nautilus/live': { target: process.env.RTB_LAB_URL, ws: true, changeOrigin: true },
      } : {}),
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
        bypass: (req) => (isPrivateDataPath(req.url) ? false : undefined),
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
