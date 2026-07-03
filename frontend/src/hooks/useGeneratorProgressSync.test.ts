/**
 * Tests for useGeneratorProgressSync — always-mounted generator progress
 * bridge fix (FIX 4 / R4 #6).
 *
 * Verifies that useGeneratorStore advances from useStore.generatorProgress
 * even when ProgressPanel (the old home of this bridge) is not mounted.
 */
import { describe, it, expect, beforeEach } from 'vitest'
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
