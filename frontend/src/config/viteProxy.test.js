// @vitest-environment node
// The Vite config loads esbuild-backed plugins, which require Node's TextEncoder.
import config from '../../vite.config.js'

const api = config.server.proxy['/api']

describe('Vite dev proxy private Data routes', () => {
  it.each([
    '/api/data/v1/research/live-inputs',
    '/api/data/v1/research/live-inputs?x=1',
    '/api/data/v1/anything',
    '/api/data%2Fv1/research/live-inputs',
    '/api/DATA/v1/research/live-inputs',
    '/api//data/v1/research/live-inputs',
    '/api/data/./v1/research/live-inputs',
  ])('never forwards %s to Data', (url) => {
    // Vite answers 404 itself when bypass returns false.
    expect(api.bypass({ url })).toBe(false)
  })

  it.each(['/api/price', '/api/research/live/scenarios', '/api/dom/passive-levels?x=1', '/api/database'])(
    'keeps forwarding %s to Data', (url) => {
      expect(api.bypass({ url })).toBeUndefined()
    },
  )

  it('keeps the existing Data target', () => {
    expect(api.target).toBe('http://127.0.0.1:8000')
  })
})
