/**
 * Tests for useGeneratorProgressSync — always-mounted generator progress
 * bridge fix (FIX 4 / R4 #6).
 *
 * Verifies that useGeneratorStore advances from useStore.generatorProgress
 * even when ProgressPanel (the old home of this bridge) is not mounted.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { renderHook, act } from '@testing-library/react'
import useGeneratorProgressSync from './useGeneratorProgressSync'
import useStore from './useStore'
import { useGeneratorStore } from './useGenerator'

describe('useGeneratorProgressSync (FIX 4 / R4 #6)', () => {
  beforeEach(() => {
    useStore.setState({ generatorProgress: null })
    useGeneratorStore.setState({ status: 'idle', progress: null, runId: null, runType: null })
  })

  it('advances useGeneratorStore when generatorProgress updates, without ProgressPanel mounted', () => {
    renderHook(() => useGeneratorProgressSync())

    expect(useGeneratorStore.getState().status).toBe('idle')

    act(() => {
      useStore.setState({
        generatorProgress: { run_id: 'gen_123', status: 'backtesting', tested: 5, total_strategies: 10 },
      })
    })

    expect(useGeneratorStore.getState().status).toBe('backtesting')
    expect(useGeneratorStore.getState().runId).toBe('gen_123')
    expect(useGeneratorStore.getState().runType).toBe('auto')
  })

  it('ignores progress payloads without a run_id', () => {
    renderHook(() => useGeneratorProgressSync())

    act(() => {
      useStore.setState({ generatorProgress: { status: 'backtesting' } })
    })

    expect(useGeneratorStore.getState().status).toBe('idle')
  })
})


it('test_projects_persisted_milestone', async () => {
  useGeneratorStore.setState({
    results: [{ rank: 1, fitness_score: 999999, total_pnl: 999999 }],
    allResults: [{ rank: 1, fitness_score: 999999, total_pnl: 999999 }],
    llmTopResults: [{ rank: 1, fitness_score: 999999, total_pnl: 999999 }],
  })
  const fetchMock = vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({
      active: false,
      run_id: 'milestone_latest',
      run_type: 'milestone',
      status: 'VALIDATED',
      milestone_state: 'VALIDATED',
      fitness_score: 999999,
      financial_metrics: { total_pnl: 999999 },
    }),
  })
  vi.stubGlobal('fetch', fetchMock)

  await useGeneratorStore.getState().loadStatus()

  expect(useGeneratorStore.getState().runId).toBe('milestone_latest')
  expect(useGeneratorStore.getState().runType).toBe('milestone')
  expect(useGeneratorStore.getState().status).toBe('completed')
  expect(useGeneratorStore.getState().results).toEqual([])
  expect(useGeneratorStore.getState().allResults).toEqual([])
  expect(useGeneratorStore.getState().llmTopResults).toEqual([])
  expect(fetchMock).toHaveBeenCalledWith('/api/generator/llm/runs/active')
})

it.each([
  [false, 'stopped'],
  [true, 'generating'],
])('maps a non-terminal persisted milestone with active=%s to %s on load', async (active, expected) => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
    ok: true,
    json: async () => ({ active, run_id: 'milestone_dead', run_type: 'milestone', status: 'GENERATING', milestone_state: 'GENERATING' }),
  }))
  await useGeneratorStore.getState().loadStatus()
  expect(useGeneratorStore.getState()).toMatchObject({ runId: 'milestone_dead', runType: 'milestone', status: expected })
})
