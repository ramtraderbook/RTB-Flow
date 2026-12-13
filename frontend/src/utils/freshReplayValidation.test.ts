import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import {
  validateWithFreshReplay,
  failedReplayFilters,
  replayFilterLabel,
} from './freshReplayValidation'

const APPROVAL = {
  verdict: 'REJECTED',
  checks: [
    { filter: 'has_trades', observed: 40, required: 1, comparison: '>=', passed: true },
    { filter: 'max_drawdown_pct', observed: 22.5, required: 15, comparison: '<=', passed: false },
  ],
}

function installFetch(overrides: Record<string, any> = {}) {
  const calls: Array<{ url: string; method: string; body: any }> = []
  let statusPolls = 0
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (url: any, opts: any) => {
    const u = String(url)
    const method = (opts && opts.method) || 'GET'
    calls.push({ url: u, method, body: opts && opts.body ? JSON.parse(opts.body) : null })
    const json = (data: any, ok = true, status = 200) => ({ ok, status, json: async () => data }) as any
    if (u.endsWith('/api/generator/strategies/7/replay-approval-preflight')) {
      return overrides.preflight ?? json({ ready: true })
    }
    if (u.endsWith('/prepare-replay')) return json(overrides.gateStart ?? { status: 'ready' })
    if (u.endsWith('/fidelity-gates')) return json(overrides.gateStatus ?? { status: 'ready' })
    if (u.endsWith('/api/generator/runs/run_1')) {
      return json(overrides.run ?? { date_from: '2026-03-01', date_to: '2026-03-31', initial_capital: 1000, leverage: 3 })
    }
    if (u.endsWith('/api/generator/strategies/7') && method === 'GET') {
      return json(overrides.detail ?? { yaml_content: 'name: x\n' })
    }
    if (u.endsWith('/api/nautilus/backtest/run') && method === 'POST') {
      return overrides.launch ?? json({ run_id: 'fresh_1' })
    }
    if (u.includes('/api/nautilus/backtest/runs/fresh_1/status')) {
      statusPolls += 1
      if (overrides.statusNotFound) return json({ detail: 'Run not found' }, false, 404)
      const sequence = overrides.statuses ?? ['done']
      return json({ status: sequence[Math.min(statusPolls - 1, sequence.length - 1)], error_msg: 'boom' })
    }
    if (u.endsWith('/api/generator/strategies/7/promote') && method === 'POST') {
      return overrides.promote ?? json({ status: 'recorded', replay_approval: APPROVAL })
    }
    return json({})
  })
  return calls
}

const noSleep = async () => {}

describe('validateWithFreshReplay', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
  })
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('launches a no-cache faithful replay over the screening window and returns the verdict', async () => {
    const calls = installFetch()
    const phases: string[] = []
    const result = await validateWithFreshReplay({
      strategyId: 7, runId: 'run_1', sleep: noSleep, onPhase: (p) => phases.push(p),
    })

    expect(result.freshRunId).toBe('fresh_1')
    expect(result.replayApproval).toEqual(APPROVAL)
    expect(phases).toEqual(['launching', 'running', 'approving'])
    const launch = calls.find((c) => c.url.endsWith('/api/nautilus/backtest/run'))
    expect(launch?.body).toMatchObject({
      yaml_content: 'name: x\n', date_from: '2026-03-01', date_to: '2026-03-31',
      fees_pct: 0.055, maker_fees_pct: 0.02, slippage_pct: 0.01,
      capital: 1000, leverage: 3, execution_mode: 'nautilus_trade_fill', cache_mode: 'none',
    })
    const promote = calls.find((c) => c.url.endsWith('/promote'))
    expect(promote?.body).toEqual({ nautilus_run_id: 'fresh_1' })
  })

  it('launches the requested full window rather than the milestone design slice', async () => {
    const calls = installFetch({ run: { date_from: '2026-03-01', date_to: '2026-03-24', full_replay_window: { date_from: '2026-03-01', date_to: '2026-03-31' } } })
    await validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })
    expect(calls.find(c => c.url.endsWith('/api/nautilus/backtest/run'))?.body.date_to).toBe('2026-03-31')
  })

  it('waits for integrated gates before launching or promoting', async () => {
    const calls = installFetch({ preflight: { ok: true, json: async () => ({ ready: true, fidelity_refresh: true }) }, gateStart: { status: 'running' } })
    const phases: string[] = []
    await validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep, onPhase: p => phases.push(p) })
    expect(phases).toContain('gates')
    expect(calls.findIndex(c => c.url.endsWith('/fidelity-gates'))).toBeLessThan(calls.findIndex(c => c.url.endsWith('/backtest/run')))
    expect(calls.filter(c => c.url.endsWith('/prepare-replay'))).toHaveLength(1)
  })

  it.each(['failed', 'interrupted', 'invalid'])('blocks Replay and promotion when gates are %s', async status => {
    const calls = installFetch({ preflight: { ok: true, json: async () => ({ ready: true, fidelity_refresh: true }) }, gateStart: { status, message: 'gate problem' } })
    await expect(validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })).rejects.toThrow()
    expect(calls.some(c => c.url.endsWith('/backtest/run') || c.url.endsWith('/promote'))).toBe(false)
  })

  it('uses the persisted run economics for the associated launch', async () => {
    const calls = installFetch({ run: { date_from: '2026-03-01', date_to: '2026-03-31', initial_capital: 1000, leverage: 3, config: { taker_fee: 0.001, maker_fee: 0.0004, slippage_pct: 0.03 } } })
    await validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })
    expect(calls.find((c) => c.url.endsWith('/api/nautilus/backtest/run'))?.body).toMatchObject({ fees_pct: 0.1, maker_fees_pct: 0.04, slippage_pct: 0.03 })
  })

  it('exposes the interrupted replay id from a rejected launch without polling', async () => {
    const calls = installFetch({ launch: { ok: false, status: 409, json: async () => ({ detail: { code: 'interrupted_replay_exists', run_id: 'naut_old', message: 'Interrupted Replay naut_old may still be running' } }) } })
    await expect(validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })).rejects.toMatchObject({ interruptedReplayId: 'naut_old', message: expect.stringContaining('naut_old') })
    expect(calls.some((c) => c.url.includes('/status'))).toBe(false)
  })
  it('sends the explicit supersede option only when requested', async () => {
    const calls = installFetch()
    await validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep, supersedeInterrupted: true })
    expect(calls.find((c) => c.url.endsWith('/api/nautilus/backtest/run'))?.body.supersede_interrupted).toBe(true)
  })
  it('polls the server deduplicated replay id', async () => {
    const calls = installFetch({ launch: { ok: true, status: 200, json: async () => ({ run_id: 'fresh_1', deduplicated: true }) } })
    const result = await validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })
    expect(result.freshRunId).toBe('fresh_1')
    expect(calls.filter((c) => c.url.endsWith('/api/nautilus/backtest/run'))).toHaveLength(1)
    expect(calls.some((c) => c.url.includes('/runs/fresh_1/status'))).toBe(true)
  })

  it('resumes an existing replay without launching another', async () => {
    const calls = installFetch()
    const phases: string[] = []
    const result = await validateWithFreshReplay({
      strategyId: 7, runId: 'run_1', resumeRunId: 'fresh_1', sleep: noSleep,
      onPhase: (phase) => phases.push(phase),
    })
    expect(result.freshRunId).toBe('fresh_1')
    expect(phases).toEqual(['running', 'approving'])
    expect(calls.some((c) => c.url.endsWith('/api/nautilus/backtest/run'))).toBe(false)
  })

  it('keeps waiting far beyond the old six-minute cap', async () => {
    // 300 polls at 3 s = 15 minutes of replay before it finishes.
    const statuses = [...Array(300).fill('running'), 'done']
    const calls = installFetch({ statuses })
    const result = await validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })
    expect(result.freshRunId).toBe('fresh_1')
    expect(calls.filter((c) => c.url.includes('/status')).length).toBe(301)
  })

  it('gives up only after the configured maximum wait', async () => {
    installFetch({ statuses: ['running'] })
    await expect(
      validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep, pollMs: 1000, maxWaitMs: 5000 }),
    ).rejects.toThrow(/did not finish in time/)
  })

  it('fails loudly when the run has no date window, without launching', async () => {
    const calls = installFetch({ run: {} })
    await expect(validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })).rejects.toThrow(
      /no date window/,
    )
    expect(calls.some((c) => c.url.endsWith('/api/nautilus/backtest/run'))).toBe(false)
  })

  it('surfaces a replay error and never promotes', async () => {
    const calls = installFetch({ statuses: ['running', 'error'] })
    await expect(validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })).rejects.toThrow(
      /Fresh replay failed: boom/,
    )
    expect(calls.some((c) => c.url.endsWith('/promote'))).toBe(false)
  })

  it('surfaces the gate message when promotion is rejected', async () => {
    installFetch({
      promote: {
        ok: false, status: 422,
        json: async () => ({ detail: { error: 'REPLAY_APPROVAL_UNAVAILABLE', message: 'no operator filters' } }),
      },
    })
    await expect(validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })).rejects.toThrow(
      /no operator filters/,
    )
  })

  it('returns a null approval when the backend sends none', async () => {
    installFetch({ promote: { ok: true, status: 200, json: async () => ({ ok: true }) } })
    const result = await validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })
    expect(result.replayApproval).toBeNull()
  })

  it('stops immediately when the replay was cancelled', async () => {
    const calls = installFetch({ statuses: ['cancelled'] })
    const sleep = vi.fn(noSleep)
    await expect(
      validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep }),
    ).rejects.toThrow(/cancelled/i)
    expect(sleep).not.toHaveBeenCalled()
    expect(calls.some((c) => c.url.endsWith('/promote'))).toBe(false)
  })

  it('stops after a few polls when the backend no longer knows the run', async () => {
    // e.g. the backend restarted: its replay state lives in memory.
    const calls = installFetch({ statusNotFound: true })
    await expect(
      validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep }),
    ).rejects.toThrow(/no longer known/i)
    expect(calls.filter((c) => c.url.includes('/status')).length).toBe(3)
    expect(calls.some((c) => c.url.endsWith('/promote'))).toBe(false)
  })

  it('refuses to launch when the backend says approval cannot be evaluated', async () => {
    const calls = installFetch({
      preflight: { ok: true, status: 200, json: async () => ({ ready: false, reason: 'no_operator_filters' }) },
    })
    await expect(validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })).rejects.toThrow(
      /stored no filters.*No Replay was launched/,
    )
    expect(calls.some((c) => c.url.endsWith('/api/nautilus/backtest/run'))).toBe(false)
  })

  it('names the indicators a Replay cannot validate and does not launch', async () => {
    const calls = installFetch({
      preflight: {
        ok: true,
        status: 200,
        json: async () => ({ ready: false, reason: 'replay_cannot_validate', unsupported_indicators: ['value_area_state_1D'] }),
      },
    })
    await expect(validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })).rejects.toThrow(
      /Replay does not validate.*value_area_state_1D.*No Replay was launched/,
    )
    expect(calls.some((c) => c.url.endsWith('/api/nautilus/backtest/run'))).toBe(false)
  })

  it('does not block on a backend without the preflight endpoint', async () => {
    installFetch({ preflight: { ok: false, status: 404, json: async () => ({}) } })
    const result = await validateWithFreshReplay({ strategyId: 7, runId: 'run_1', sleep: noSleep })
    expect(result.freshRunId).toBe('fresh_1')
  })

  it('requires a run context', async () => {
    await expect(validateWithFreshReplay({ strategyId: 7, runId: '', sleep: noSleep })).rejects.toThrow(
      /No active run context/,
    )
  })
})

describe('replay approval helpers', () => {
  it('lists only the failed filters with readable labels', () => {
    expect(failedReplayFilters(APPROVAL as any)).toEqual(['Drawdown máx. %'])
    expect(failedReplayFilters(null)).toEqual([])
    expect(failedReplayFilters({ verdict: 'REJECTED', checks: 1 } as any)).toEqual([])
  })

  it('falls back to the raw key for an unknown filter', () => {
    expect(replayFilterLabel('future_filter')).toBe('future_filter')
  })
})
