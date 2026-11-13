import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { getReplayValidationState, resetReplayValidations, restoreReplayValidation, startReplayValidation } from './replayValidationStore'

const record = { strategyId: '7', owningRunId: 'gen1', replayRunId: 'naut_1', dateFrom: '2026-01-01', dateTo: '2026-01-02', capital: 500, leverage: 5 }

describe('reload recovery', () => {
  beforeEach(() => { localStorage.clear(); resetReplayValidations() })
  afterEach(() => vi.restoreAllMocks())
  it('handles denied storage reads without launching automatically', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new DOMException('denied', 'SecurityError') })
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    const restored = await restoreReplayValidation(7, 'gen1')
    expect(restored.storageWarning).toMatch(/storage/i)
    expect(fetchSpy).not.toHaveBeenCalled()
  })
  it('continues one in-memory launch when storage quota is exceeded', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('quota', 'QuotaExceededError') })
    let finishStatus: ((value: Response) => void) | undefined
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
      const path = String(url)
      if (path.endsWith('/replay-approval-preflight')) return { ok: true, json: async () => ({ ready: true }) } as Response
      if (path.endsWith('/runs/gen1')) return { ok: true, json: async () => ({ date_from: record.dateFrom, date_to: record.dateTo }) } as Response
      if (path.endsWith('/strategies/7')) return { ok: true, json: async () => ({ yaml_content: 'name: x' }) } as Response
      if (path.endsWith('/backtest/run')) return { ok: true, json: async () => ({ run_id: 'fresh_1' }) } as Response
      if (path.endsWith('/status')) return new Promise<Response>((resolve) => { finishStatus = resolve })
      return { ok: true, json: async () => ({ replay_approval: null }) } as Response
    })
    const first = startReplayValidation(7, 'gen1')
    await vi.waitFor(() => expect(finishStatus).toBeDefined())
    expect(getReplayValidationState(7).storageWarning).toMatch(/storage/i)
    const second = startReplayValidation(7, 'gen1')
    expect(second).toBe(first)
    finishStatus!({ ok: true, json: async () => ({ status: 'done' }) } as Response)
    expect((await first).freshRunId).toBe('fresh_1')
    expect(fetchSpy.mock.calls.filter(([url]) => String(url).endsWith('/backtest/run'))).toHaveLength(1)
  })
  it('clears a definitive launch rejection but retains an unknown network outcome', async () => {
    let networkFailure = false
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
      const path = String(url)
      if (path.endsWith('/replay-approval-preflight')) return { ok: true, json: async () => ({ ready: true }) } as Response
      if (path.endsWith('/runs/gen1')) return { ok: true, json: async () => ({ date_from: record.dateFrom, date_to: record.dateTo }) } as Response
      if (path.endsWith('/strategies/7')) return { ok: true, json: async () => ({ yaml_content: 'name: x' }) } as Response
      if (networkFailure) throw new Error('network offline')
      return { ok: false, status: 409, json: async () => ({ detail: 'rejected' }) } as Response
    })
    expect((await startReplayValidation(7, 'gen1')).error).toBe('rejected')
    expect(localStorage.getItem('generator-replay:7')).toBeNull()
    networkFailure = true
    expect((await startReplayValidation(7, 'gen1')).error).toBe('network offline')
    expect(JSON.parse(localStorage.getItem('generator-replay:7')!).replayRunId).toBeNull()
    const calls = fetchSpy.mock.calls.length
    expect((await startReplayValidation(7, 'gen1')).error).toMatch(/outcome unknown/)
    expect(fetchSpy).toHaveBeenCalledTimes(calls)
  })
  it.each(['error', 'cancelled', 'interrupted', 'done'])('clears a restored %s replay without launching', async (status) => {
    localStorage.setItem('generator-replay:7', JSON.stringify(record))
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
      const path = String(url)
      if (path.includes('generator-association')) return { ok: true, json: async () => ({ run_id: record.replayRunId, context: { strategy_id: 7, generator_run_id: 'gen1', date_from: record.dateFrom, date_to: record.dateTo, capital: 500, leverage: 5 } }) } as Response
      if (path.endsWith('/status')) return { ok: true, json: async () => ({ status }) } as Response
      return { ok: false, status: 422, json: async () => ({ detail: 'promotion rejected' }) } as Response
    })
    const result = await restoreReplayValidation(7, 'gen1')
    expect(result.error).toBeTruthy()
    expect(localStorage.getItem('generator-replay:7')).toBeNull()
    expect(fetchSpy.mock.calls.some(([url]) => String(url).endsWith('/backtest/run'))).toBe(false)
  })
  it('retains done association during failed promote and resumes the same replay after reload', async () => {
    localStorage.setItem('generator-replay:7', JSON.stringify(record))
    let fail = true
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
      const path = String(url)
      if (path.includes('generator-association')) return { ok: true, json: async () => ({ run_id: record.replayRunId, context: { strategy_id: 7, generator_run_id: 'gen1', date_from: record.dateFrom, date_to: record.dateTo, capital: 500, leverage: 5 } }) } as Response
      if (path.endsWith('/status')) return { ok: true, json: async () => ({ status: 'done' }) } as Response
      expect(localStorage.getItem('generator-replay:7')).not.toBeNull()
      if (fail) throw new Error('offline')
      return { ok: false, status: 422, json: async () => ({ detail: 'rejected' }) } as Response
    })
    expect((await restoreReplayValidation(7, 'gen1')).error).toBe('offline')
    expect(localStorage.getItem('generator-replay:7')).not.toBeNull()
    resetReplayValidations()
    fail = false
    expect((await restoreReplayValidation(7, 'gen1')).error).toBe('rejected')
    expect(localStorage.getItem('generator-replay:7')).toBeNull()
    expect(fetchSpy.mock.calls.some(([url]) => String(url).endsWith('/backtest/run'))).toBe(false)
  })
  it('rejects a mismatched association without launching', async () => {
    localStorage.setItem('generator-replay:7', JSON.stringify(record))
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue({ ok: false, status: 409 } as Response)
    await restoreReplayValidation(7, 'gen1')
    expect(fetchSpy).toHaveBeenCalledTimes(1)
    expect(localStorage.getItem('generator-replay:7')).toBeNull()
    expect(getReplayValidationState(7).error).toMatch(/association/i)
  })
  it('does not restore an entry for another owning run', async () => {
    localStorage.setItem('generator-replay:7', JSON.stringify(record))
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    await restoreReplayValidation(7, 'other')
    expect(fetchSpy).not.toHaveBeenCalled()
    expect(getReplayValidationState(7).error).toMatch(/association/i)
  })
})

describe('JD round 4 store state', () => {
  beforeEach(() => { localStorage.clear(); resetReplayValidations() })
  afterEach(() => vi.restoreAllMocks())
  const baseFetch = (path: string) => {
    if (path.endsWith('/replay-approval-preflight')) return { ok: true, json: async () => ({ ready: true }) } as Response
    if (path.endsWith('/runs/gen1')) return { ok: true, json: async () => ({ date_from: record.dateFrom, date_to: record.dateTo }) } as Response
    if (path.endsWith('/strategies/7')) return { ok: true, json: async () => ({ yaml_content: 'name: x' }) } as Response
    return null
  }
  it('keeps a tombstone when storage removal fails so a stale record never resurrects (JD-A-004)', async () => {
    localStorage.setItem('generator-replay:7', JSON.stringify(record))
    const remove = vi.spyOn(Storage.prototype, 'removeItem').mockImplementation(() => { throw new DOMException('denied', 'SecurityError') })
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
      const path = String(url)
      if (path.includes('generator-association')) return { ok: false, status: 409, json: async () => ({}) } as Response
      const base = baseFetch(path); if (base) return base
      if (path.endsWith('/backtest/run')) return { ok: true, json: async () => ({ run_id: 'fresh_new' }) } as Response
      if (path.endsWith('/status')) return { ok: true, json: async () => ({ status: 'done' }) } as Response
      return { ok: true, json: async () => ({ replay_approval: null }) } as Response
    })
    expect((await restoreReplayValidation(7, 'gen1')).error).toMatch(/unavailable or mismatched/)
    remove.mockRestore()
    const result = await startReplayValidation(7, 'gen1')
    expect(result.freshRunId).toBe('fresh_new')
    expect(fetchSpy.mock.calls.filter(([u]) => String(u).endsWith('/backtest/run'))).toHaveLength(1)
  })
  it('clears interruptedReplayId and stale error after a successful explicit relaunch (JD-B-004)', async () => {
    let launches = 0
    vi.spyOn(globalThis, 'fetch').mockImplementation(async (url) => {
      const path = String(url)
      const base = baseFetch(path); if (base) return base
      if (path.endsWith('/backtest/run')) {
        launches += 1
        if (launches === 1) return { ok: false, status: 409, json: async () => ({ detail: { code: 'interrupted_replay_exists', run_id: 'naut_old', started_at: 1, message: 'Interrupted Replay naut_old may still be running; explicit relaunch required' } }) } as Response
        return { ok: true, json: async () => ({ run_id: 'fresh_2' }) } as Response
      }
      if (path.endsWith('/status')) return { ok: true, json: async () => ({ status: 'done' }) } as Response
      return { ok: true, json: async () => ({ replay_approval: null }) } as Response
    })
    const first = await startReplayValidation(7, 'gen1')
    expect(first.interruptedReplayId).toBe('naut_old')
    const second = await startReplayValidation(7, 'gen1', true)
    expect(second.freshRunId).toBe('fresh_2')
    expect(second.interruptedReplayId ?? null).toBeNull()
    expect(second.error).toBeNull()
  })
})
