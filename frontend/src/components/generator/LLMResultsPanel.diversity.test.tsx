import { render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import LLMResultsPanel from './LLMResultsPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('shows persisted mechanism diversity in milestone results without the quality dashboard', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'milestone', runType: 'milestone', status: 'completed', llmIterations: [], llmTopResults: [] }, true)
  const fetcher = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({
    state: 'COMPLETED_NO_VALIDATED_CANDIDATE', shortlist: [], attempts: [],
    mechanism_diversity: { yaml_count: 3, unparseable_count: 1, distinct_mechanisms: 2, distinct_indicators: 4, normalized_entropy: 0.58, dominant_share: 0.75, dominant_mechanism: { direction: 'LONG', families: ['orderflow'] } },
  }) }))
  vi.stubGlobal('fetch', fetcher)
  render(<LLMResultsPanel section="results" />)
  const block = await screen.findByRole('region', { name: 'Diversidad de mecanismos' })
  expect(within(block).getByText(/Mecanismos distintos: 2/)).toBeVisible()
  expect(within(block).getByText(/Indicadores distintos: 4/)).toBeVisible()
  expect(within(block).getByText(/Entropía de mecanismos: 0,58/)).toBeVisible()
  expect(within(block).getByText(/75,0 %/)).toBeVisible()
  expect(within(block).getByText(/YAML parseados: 3/)).toBeVisible()
  expect(within(block).getByText(/No parseables: 1/)).toBeVisible()
  expect(fetcher.mock.calls.every((args: any[]) => !String(args[0]).includes('/quality'))).toBe(true)
})
