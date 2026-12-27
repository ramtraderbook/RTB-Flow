// Development only: ?demo=running|paused|never|closing shows a fixture instead of the paper endpoints.
const FILES = { running: 'running', paused: 'paused', never: 'never-started', closing: 'closing' }
const fixtures = import.meta.env.DEV ? import.meta.glob('./__fixtures__/paper-*.json') : {}

export function demoName(params) {
  const name = params.get('demo')
  return import.meta.env.DEV && Object.hasOwn(FILES, name ?? '') ? name : null
}

export async function loadDemo(name) {
  const module = await fixtures[`./__fixtures__/paper-${FILES[name]}.json`]()
  const fixture = module.default
  const entry = (data) => ({ data, error: null, stale: false, loaded: true })
  return {
    status: entry(fixture.status),
    tradesA: entry(fixture.trades.A),
    tradesB: entry(fixture.trades.B),
    equityA: entry(fixture.equity.A),
    equityB: entry(fixture.equity.B),
    nextDecisionTs: fixture.score.next_decision_ts,
  }
}
