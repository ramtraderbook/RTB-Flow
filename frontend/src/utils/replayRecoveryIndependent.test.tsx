import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import {
  resetReplayValidations,
  restoreReplayValidation,
  startReplayValidation,
} from './replayValidationStore'

beforeEach(() => {
  localStorage.clear()
  resetReplayValidations()
})

afterEach(() => vi.restoreAllMocks())

it('waits for association verification and joins tracking without launching', async () => {
  localStorage.setItem('generator-replay:7', JSON.stringify({
    strategyId: '7',
    owningRunId: 'gen1',
    replayRunId: 'existing',
    dateFrom: '2026-01-01',
    dateTo: '2026-01-02',
    capital: 500,
    leverage: 5,
  }))
  let release!: (response: Response) => void
  const fetchSpy = vi.spyOn(globalThis, 'fetch').mockImplementation(
    async (input) => {
      const path = String(input)
      if (path.includes('/generator-association?')) {
        return new Promise<Response>((resolve) => { release = resolve })
      }
      if (path.endsWith('/existing/status')) {
        return new Response(JSON.stringify({ status: 'cancelled' }))
      }
      throw new Error(`Unexpected request: ${path}`)
    },
  )

  const restored = restoreReplayValidation(7, 'gen1')
  expect(startReplayValidation(7, 'gen1')).toBe(restored)
  expect(fetchSpy).toHaveBeenCalledTimes(1)
  release(new Response(JSON.stringify({
    run_id: 'existing',
    context: {
      strategy_id: 7,
      generator_run_id: 'gen1',
      date_from: '2026-01-01',
      date_to: '2026-01-02',
      capital: 500,
      leverage: 5,
    },
  })))

  expect((await restored).error).toBe(
    'Fresh replay existing was cancelled before finishing; nothing was recorded.',
  )
  expect(fetchSpy.mock.calls.map(([input]) => String(input))).toEqual([
    '/api/nautilus/backtest/runs/existing/generator-association?strategy_id=7&generator_run_id=gen1',
    '/api/nautilus/backtest/runs/existing/status',
  ])
  expect(localStorage.getItem('generator-replay:7')).toBeNull()
})
