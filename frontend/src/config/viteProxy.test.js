// @vitest-environment node
import { afterEach, describe, expect, it, vi } from 'vitest'

afterEach(() => { vi.doUnmock('vite'); vi.unstubAllEnvs(); vi.resetModules() })

const paths = ['/api/cache', '/api/nautilus/backtest', '/api/nautilus/live', '/api/nautilus/fleet', '/api/robustness', '/api/campaigns', '/api/generator', '/api/research']
async function config(profile, target = '') {
  vi.stubEnv('VITE_APP_PROFILE', profile)
  vi.stubEnv('RTB_LAB_URL', target)
  vi.resetModules()
  const definition = (await import('../../vite.config.js')).default
  return (typeof definition === 'function' ? definition({ mode: 'test', command: 'serve' }) : definition).server.proxy
}

describe('Vite dev proxy private Data routes', () => {
  it.each([
    '/api/data/v1/research/live-inputs', '/api/data/v1/research/live-inputs?x=1',
    '/api/data/v1/anything', '/api/data%2Fv1/research/live-inputs',
    '/api/DATA/v1/research/live-inputs', '/api//data/v1/research/live-inputs',
    '/api/data/./v1/research/live-inputs',
  ])('never forwards %s to Data', async url => {
    expect((await config(''))['/api'].bypass({ url })).toBe(false)
  })
  it.each(['/api/price', '/api/research/live/scenarios', '/api/dom/passive-levels?x=1', '/api/database'])('keeps forwarding %s to Data', async url => {
    expect((await config(''))['/api'].bypass({ url })).toBeUndefined()
  })
  it('keeps the existing Data target', async () => {
    expect((await config(''))['/api'].target).toBe('http://127.0.0.1:8000')
  })
})

describe('Vite split proxy', () => {
  it('uses Vite resolved environment for Lab routing', async () => {
    vi.stubEnv('VITE_APP_PROFILE', '')
    vi.stubEnv('RTB_LAB_URL', '')
    const loadEnv = vi.fn(() => ({ VITE_APP_PROFILE: 'lab' }))
    vi.doMock('vite', async importOriginal => ({ ...await importOriginal(), loadEnv }))
    vi.resetModules()
    const definition = (await import('../../vite.config.js')).default
    expect(typeof definition).toBe('function')
    const proxy = definition({ mode: 'test', command: 'serve' }).server.proxy
    expect(loadEnv).toHaveBeenCalledWith('test', process.cwd(), '')
    for (const path of ['/api/generator', '/api/cache', '/api/nautilus/backtest', '/api/research', '/ws/lab/generator']) {
      expect(proxy[path].target).toBe('http://127.0.0.1:8001')
    }
    expect(proxy['/ws/lab/generator'].ws).toBe(true)
  })
  it.each(['', 'data'])('preserves Data routing for profile %s', async profile => {
    const proxy = await config(profile)
    expect(Object.keys(proxy)).toEqual(['/api/ws', '/api'])
    expect(proxy['/api'].target).toBe('http://127.0.0.1:8000')
  })
  it.each(['', 'data'])('preserves HEAD proxy keys with override for %s', async profile => {
    const proxy = await config(profile, 'http://127.0.0.1:9000')
    expect(Object.keys(proxy)).toEqual([
      '/api/cache', '/api/nautilus/backtest', '/api/nautilus/live',
      '/api/nautilus/fleet', '/api/robustness', '/api/campaigns',
      '/ws/nautilus/live', '/api/ws', '/api',
    ])
  })
  it.each([['lab', '', 'http://127.0.0.1:8001'], ['lab', 'http://lab:9000', 'http://lab:9000']])('routes Lab paths for %s with override %s', async (profile, override, target) => {
    const proxy = await config(profile, override)
    for (const path of paths) expect(proxy[path]).toEqual({ target, changeOrigin: true })
    for (const path of ['/ws/nautilus/live', '/ws/lab/generator']) expect(proxy[path]).toEqual({ target, changeOrigin: true, ws: true })
    expect(proxy['/api/ws']).toEqual({ target: 'ws://127.0.0.1:8000', ws: true })
    expect(proxy['/api'].target).toBe('http://127.0.0.1:8000')
    expect(proxy['/api'].bypass({ url: '/api/%64ata//v1/private' })).toBe(false)
    expect(proxy['/api'].bypass({ url: '/api/price' })).toBeUndefined()
    expect(proxy['/api/analysis']).toEqual({ target, changeOrigin: true })
    expect(proxy['/api/analysis/snapshot']).toEqual({ target: 'http://127.0.0.1:8000', changeOrigin: true })
    expect(Object.keys(proxy).indexOf('/api/analysis/snapshot')).toBeLessThan(Object.keys(proxy).indexOf('/api/analysis'))
  })
})
