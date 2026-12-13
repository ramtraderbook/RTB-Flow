import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import LLMResultsPanel from './LLMResultsPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => {
  vi.unstubAllGlobals()
  useGeneratorStore.setState(initial, true)
})

it('explains repeated abstention in the visible milestone results', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'abstention', runType: 'milestone', status: 'completed', llmIterations: [], llmTopResults: [] }, true)
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({
    state: 'COMPLETED_NO_VALIDATED_CANDIDATE', terminal_reason: 'repeated_abstention', shortlist: [], attempts: [], total_cost_usd: 1.25,
  }) })))
  render(<LLMResultsPanel section="results" />)
  const summary = await screen.findByRole('region', { name: 'Resumen de la corrida' })
  expect(await within(summary).findByText(/Detenida por abstenciones repetidas del modelo/)).toBeVisible()
  expect(screen.queryByText(/El modelo respondió sin una estrategia dos veces seguidas\. El costo ya incurrido se mantiene\./)).not.toBeInTheDocument()
  expect(screen.getByText('Abstenciones repetidas; el costo incurrido se mantiene.')).toBeVisible()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Abstenciones repetidas' }))
  expect(screen.getByText(/El modelo respondió sin una estrategia dos veces seguidas\. El costo ya incurrido se mantiene\./)).toBeVisible()
  expect(within(summary).getByText('1,25 USD')).toBeVisible()
})
