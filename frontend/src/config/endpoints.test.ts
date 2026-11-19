import { afterEach, describe, expect, it, vi } from 'vitest'

afterEach(() => {
  vi.unstubAllEnvs()
  vi.resetModules()
})

describe('Lab endpoints', () => {
  it('uses the page origin for Lab by default', async () => {
    vi.stubEnv('VITE_APP_PROFILE', 'lab')
    vi.stubEnv('VITE_LAB_URL', '')
    vi.stubEnv('VITE_LAB_WS_URL', '')
    const endpoints = await import('./endpoints')
    expect(endpoints.LAB_API_BASE).toBe(window.location.origin)
    expect(endpoints.LAB_WS_BASE).toBe(window.location.origin.replace(/^http/, 'ws'))
  })

  it('preserves Data defaults for data profile', async () => {
    vi.stubEnv('VITE_APP_PROFILE', 'data')
    vi.stubEnv('VITE_LAB_URL', '')
    vi.stubEnv('VITE_LAB_WS_URL', '')
    const endpoints = await import('./endpoints')
    expect(endpoints.LAB_API_BASE).toBe(endpoints.API_BASE)
    expect(endpoints.LAB_WS_BASE).toBe(endpoints.WS_BASE)
  })
  it('defaults to the existing Data HTTP and WS bases', async () => {
    vi.stubEnv('VITE_LAB_URL', '')
    vi.stubEnv('VITE_LAB_WS_URL', '')
    const endpoints = await import('./endpoints')
    expect(endpoints.LAB_API_BASE).toBe(endpoints.API_BASE)
    expect(endpoints.LAB_WS_BASE).toBe(endpoints.WS_BASE)
  })

  it('uses explicit Lab HTTP and WS bases without changing Data bases', async () => {
    vi.stubEnv('VITE_APP_PROFILE', 'lab')
    vi.stubEnv('VITE_LAB_URL', 'https://lab.example')
    vi.stubEnv('VITE_LAB_WS_URL', 'wss://lab.example')
    const endpoints = await import('./endpoints')
    expect(endpoints.LAB_API_BASE).toBe('https://lab.example')
    expect(endpoints.LAB_WS_BASE).toBe('wss://lab.example')
    expect(endpoints.API_BASE).not.toBe('https://lab.example')
    expect(endpoints.WS_BASE).not.toBe('wss://lab.example')
  })
})
