/**
 * Tests for config/endpoints.js — centralización de endpoints backend.
 *
 * Verifica:
 *  - Derivación http → ws y https → wss (evita mixed-content).
 *  - Respeta window.location.hostname (soporta acceso por IP de LAN).
 *  - El override por env (VITE_API_BASE_URL / VITE_WS_URL) gana sobre la derivación.
 *
 * NOTA: import.meta.env se resuelve al import del módulo, por eso usamos
 * vi.stubEnv + vi.resetModules() y un import dinámico para poder probar
 * distintos valores de env por test.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'

function setLocation({ protocol, hostname }) {
  Object.defineProperty(window, 'location', {
    value: { protocol, hostname },
    writable: true,
    configurable: true,
  })
}

describe('config/endpoints', () => {
  const originalLocation = window.location

  beforeEach(() => {
    vi.resetModules()
    vi.unstubAllEnvs()
  })

  afterEach(() => {
    Object.defineProperty(window, 'location', {
      value: originalLocation,
      writable: true,
      configurable: true,
    })
    vi.unstubAllEnvs()
  })

  it('deriva ws:// cuando la página es http (dev local)', async () => {
    setLocation({ protocol: 'http:', hostname: 'localhost' })
    const { WS_BASE } = await import('./endpoints.js')
    expect(WS_BASE).toBe('ws://localhost:8000')
  })

  it('deriva wss:// cuando la página es https (evita mixed-content)', async () => {
    setLocation({ protocol: 'https:', hostname: 'midominio.com' })
    const { WS_BASE } = await import('./endpoints.js')
    expect(WS_BASE).toBe('wss://midominio.com:8000')
  })

  it('respeta window.location.hostname (soporta acceso por IP de LAN)', async () => {
    setLocation({ protocol: 'http:', hostname: '192.168.1.50' })
    const { API_BASE, WS_BASE } = await import('./endpoints.js')
    expect(API_BASE).toBe('http://192.168.1.50:8000')
    expect(WS_BASE).toBe('ws://192.168.1.50:8000')
  })

  it('el override por env (VITE_API_BASE_URL) gana sobre la derivación de host', async () => {
    setLocation({ protocol: 'http:', hostname: 'localhost' })
    vi.stubEnv('VITE_API_BASE_URL', 'https://tunel.ejemplo.com')
    const { API_BASE } = await import('./endpoints.js')
    expect(API_BASE).toBe('https://tunel.ejemplo.com')
  })

  it('el override por env (VITE_WS_URL) gana sobre la derivación de host', async () => {
    setLocation({ protocol: 'http:', hostname: 'localhost' })
    vi.stubEnv('VITE_WS_URL', 'wss://tunel.ejemplo.com')
    const { WS_BASE } = await import('./endpoints.js')
    expect(WS_BASE).toBe('wss://tunel.ejemplo.com')
  })

  it('dev local (localhost:5173 → backend localhost:8000) queda idéntico', async () => {
    setLocation({ protocol: 'http:', hostname: 'localhost' })
    const { API_BASE, WS_BASE } = await import('./endpoints.js')
    expect(API_BASE).toBe('http://localhost:8000')
    expect(WS_BASE).toBe('ws://localhost:8000')
  })
})
