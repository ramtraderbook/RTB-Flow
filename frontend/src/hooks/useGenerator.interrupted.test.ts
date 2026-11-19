import { afterEach, describe, expect, it, vi } from 'vitest'
import { useGeneratorStore } from './useGenerator'

afterEach(() => { vi.restoreAllMocks(); localStorage.clear() })

describe('terminal generator progress', () => {
  it.each(['interrupted', 'completed'])('refreshes batch results and history for %s', async status => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      const url = String(input)
      const rows = url.includes('/strategies?') ? [{ id: 1, passes_filters: 1 }] : [{ run_id: 'gen_1', status }]
      return { ok: true, json: async () => rows } as Response
    })
    localStorage.setItem('rtbflow_active_llm_run_id', 'gen_1')
    useGeneratorStore.setState({ runId: 'gen_1', runType: 'auto', activeRunStartTs: 123 })
    useGeneratorStore.getState().syncProgress({ run_id: 'gen_1', run_type: 'auto', status })
    await vi.waitFor(() => expect(useGeneratorStore.getState().runHistory).toEqual([{ run_id: 'gen_1', status }]))
    expect(useGeneratorStore.getState().results).toEqual([{ id: 1, passes_filters: 1 }])
    expect(useGeneratorStore.getState().activeRunStartTs).toBeNull()
    expect(localStorage.getItem('rtbflow_active_llm_run_id')).toBeNull()
    expect(fetchMock).toHaveBeenCalledTimes(2)
  })
})
