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
  expect(within(block).getByRole('heading', { name: 'Diversidad de mecanismos', level: 2 })).toBeVisible()
  expect(within(block).getByText(/Mecanismos distintos: 2/)).toBeVisible()
  expect(within(block).getByText(/Indicadores distintos: 4/)).toBeVisible()
  expect(block.closest('.llm-results-workspace')).toBeTruthy()
  expect(within(block).getByText(/Entropía de mecanismos: 0,58/)).toBeInTheDocument()
  expect(within(block).getByText(/75,0 %/)).toBeInTheDocument()
  expect(within(block).getByText(/YAML parseados: 3/)).toBeInTheDocument()
  expect(within(block).getByText(/No parseables: 1/)).toBeInTheDocument()
  expect(screen.getByRole('columnheader', { name: 'Rango / estrategia' })).toBeVisible()
  expect(screen.getByText('Sin candidatas de Cribado aún.').closest('tbody')).toBeTruthy()
  expect(screen.getByText('Seleccioná una candidata')).toBeVisible()
  for (const label of ['Run ID', 'Carril', 'Modelo', 'Diseño', 'Holdout', 'Estado', 'Iteraciones', 'Costo', 'Duración']) expect(within(screen.getByLabelText('Resumen de la corrida')).getByText(label)).toBeVisible()
  expect(fetcher.mock.calls.every((args: any[]) => !String(args[0]).includes('/quality'))).toBe(true)
})
