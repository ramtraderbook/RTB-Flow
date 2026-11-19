import { defineConfig, loadEnv } from 'vite'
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

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), '')
  const isLab = env.VITE_APP_PROFILE === 'lab'
  const labTarget = env.RTB_LAB_URL || (isLab ? 'http://127.0.0.1:8001' : '')
  if (mode === 'development' && !process.env.VITEST) {
    // Make the active profile visible: a shell that silently drops the variable
    // (e.g. `set "X=Y"` in PowerShell) would otherwise start the all-in-one UI.
    const profile = isLab ? `lab (API Lab ${labTarget})` : (env.VITE_APP_PROFILE || 'all-in-one (sin VITE_APP_PROFILE)')
    console.info(`[RTB-Flow] Perfil UI: ${profile}`)
  }
  return {
  plugins: [react(), tailwindcss()],
  server: {
    // Match the supervisor's IPv4 probe and fail instead of drifting ports.
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      ...(isLab ? { '/api/analysis/snapshot': { target: 'http://127.0.0.1:8000', changeOrigin: true } } : {}),
      ...(labTarget ? Object.fromEntries([
        '/api/cache', '/api/nautilus/backtest', '/api/nautilus/live',
        '/api/nautilus/fleet', '/api/robustness', '/api/campaigns',
        ...(isLab ? ['/api/generator', '/api/research', '/api/analysis'] : []),
      ].map(path => [path, { target: labTarget, changeOrigin: true }])) : {}),
      ...(labTarget ? {
        '/ws/nautilus/live': { target: labTarget, ws: true, changeOrigin: true },
        ...(isLab ? { '/ws/lab/generator': { target: labTarget, ws: true, changeOrigin: true } } : {}),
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
  }
})
