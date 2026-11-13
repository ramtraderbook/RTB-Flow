import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest'
import { getReplayValidationState, resetReplayValidations, restoreReplayValidation } from './replayValidationStore'

const record = { strategyId: '7', owningRunId: 'gen1', replayRunId: 'naut_1', dateFrom: '2026-01-01', dateTo: '2026-01-02', capital: 500, leverage: 5 }

describe('reload recovery', () => {
  beforeEach(() => { localStorage.clear(); resetReplayValidations() })
  afterEach(() => vi.restoreAllMocks())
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
