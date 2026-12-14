import { afterEach, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { useGeneratorStore } from '../../../hooks/useGenerator'
import ConfigPanel from '../ConfigPanel'
import AutoResults from './AutoResults'
import ProgressPanel from '../ProgressPanel'

const initial = useGeneratorStore.getState()
afterEach(() => { cleanup(); vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })
const evidence = { count: 14, min_notional_usdt: 100, max_attempted_notional_usdt: 50 }
it('warns in sizing and review without blocking AUTO and responds to sizing changes', () => {
  useGeneratorStore.setState({ status: 'idle', loading: false, config: { ...initial.config, initial_capital: 1000, leverage: 1, combinator: { ...initial.config.combinator, sizing_mode: 'convergence', base_pct: 5 } } })
  render(<ConfigPanel mode="auto" />)
  const sizing = within(screen.getByRole('region', { name: 'Tamaño de posición' }))
  const review = within(screen.getByRole('complementary', { name: 'Revisión previa' }))
  expect(sizing.getByText(/Orden base 50 USDT < mínimo 100 USDT/)).toBeVisible()
  expect(review.getByText(/Orden base 50 USDT < mínimo 100 USDT/)).toBeVisible()
  expect(screen.getByRole('button', { name: 'Lanzar búsqueda AUTO' })).toBeEnabled()
  fireEvent.focus(sizing.getByRole('button', { name: 'Ayuda: Mínimo nocional' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent(/Binance/)
  fireEvent.change(sizing.getByLabelText('Base posición AUTO'), { target: { value: '10' } })
  expect(sizing.queryByText(/Orden base/)).not.toBeInTheDocument()
  fireEvent.click(sizing.getByLabelText('Monto fijo (USD)'))
  fireEvent.change(sizing.getByLabelText('Monto fijo AUTO'), { target: { value: '50' } })
  expect(sizing.getByText(/Orden base 50 USDT/)).toBeVisible()
})
it('shows summed AUTO evidence and per-strategy count, but not for old rows', () => {
  useGeneratorStore.setState({ runType: 'auto', status: 'completed', selectedRunId: 'auto-1', runId: 'auto-1', allResults: [{ id: 1, strategy_name: 'Alpha', fitness_json: { min_notional_rejections: evidence } }, { id: 2, strategy_name: 'Beta', fitness_json: {} }], results: [], showAllResults: true })
  render(<AutoResults />)
  expect(screen.getByText('Entradas rechazadas por mínimo nocional: 14')).toBeVisible()
  expect(screen.getByText('14 entradas rechazadas por mínimo de 100 USDT')).toBeVisible()
  expect(screen.getByText('Beta').closest('tr')).not.toHaveTextContent('rechazadas')
})
it('shows terminal AUTO live count only when evidence exists for the selected run', () => {
  useGeneratorStore.setState({ runType: 'auto', status: 'completed', selectedRunId: 'auto-1', runId: 'auto-1', progress: {}, allResults: [{ fitness_json: { min_notional_rejections: evidence } }] })
  const { rerender } = render(<ProgressPanel />)
  expect(screen.getByText('Entradas rechazadas por mínimo nocional: 14')).toBeVisible()
  useGeneratorStore.setState({ allResults: [{ fitness_json: {} }] })
  rerender(<ProgressPanel />)
  expect(screen.queryByText(/Entradas rechazadas por mínimo nocional/)).not.toBeInTheDocument()
})

it('uses the exact 100 USDT boundary and leverage in fixed sizing', () => {
  useGeneratorStore.setState({ status: 'idle', loading: false, config: { ...initial.config, initial_capital: 1000, leverage: 1, combinator: { ...initial.config.combinator, sizing_mode: 'fixed_usd', fixed_usd_amount: 99.99 } } })
  render(<ConfigPanel mode="auto" />)
  const sizing = within(screen.getByRole('region', { name: 'Tamaño de posición' }))
  expect(sizing.getByText(/Orden base 99,99 USDT/)).toBeVisible()
  fireEvent.change(sizing.getByLabelText('Monto fijo AUTO'), { target: { value: '100' } })
  expect(sizing.queryByText(/Orden base/)).not.toBeInTheDocument()
  fireEvent.change(sizing.getByLabelText('Monto fijo AUTO'), { target: { value: '50' } })
  fireEvent.change(screen.getByLabelText('Apalancamiento AUTO'), { target: { value: '2' } })
  expect(sizing.queryByText(/Orden base/)).not.toBeInTheDocument()
})
it('does not show the AUTO warning in LLM mode', () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  useGeneratorStore.setState({ config: { ...initial.config, initial_capital: 1000, leverage: 1, combinator: { ...initial.config.combinator, sizing_mode: 'convergence', base_pct: 5 } } })
  render(<ConfigPanel mode="llm" />)
  expect(screen.queryByText(/Orden base/)).not.toBeInTheDocument()
  vi.unstubAllGlobals()
})
it('omits absent and zero evidence from AUTO summary and rows', () => {
  useGeneratorStore.setState({ runType: 'auto', status: 'completed', selectedRunId: 'auto-1', runId: 'auto-1', allResults: [{ id: 1, strategy_name: 'Old', fitness_json: null }, { id: 2, strategy_name: 'Zero', fitness_json: { min_notional_rejections: { ...evidence, count: 0 } } }], results: [], showAllResults: true })
  render(<AutoResults />)
  expect(screen.queryByText(/Entradas rechazadas por mínimo nocional/)).not.toBeInTheDocument()
  expect(screen.queryByText(/entradas rechazadas por mínimo de/)).not.toBeInTheDocument()
})
it('updates the summary from the selected run rather than the live run', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: async () => [{ id: 2, strategy_name: 'Other', fitness_json: { min_notional_rejections: { ...evidence, count: url.includes('auto-2') ? 3 : 14 } } }] })))
  useGeneratorStore.setState({ runType: 'auto', status: 'completed', selectedRunId: 'auto-1', runId: 'auto-1', allResults: [{ id: 1, strategy_name: 'First', fitness_json: { min_notional_rejections: evidence } }], results: [], showAllResults: true })
  render(<AutoResults />)
  expect(screen.getByText('Entradas rechazadas por mínimo nocional: 14')).toBeVisible()
  await act(async () => { await useGeneratorStore.getState().loadRun('auto-2') })
  expect(screen.getByText('Entradas rechazadas por mínimo nocional: 3')).toBeVisible()
  expect(screen.queryByText('Entradas rechazadas por mínimo nocional: 14')).not.toBeInTheDocument()
})
it('live does not use a different selected run’s results', () => {
  useGeneratorStore.setState({ runType: 'auto', status: 'completed', selectedRunId: 'auto-2', runId: 'auto-1', progress: {}, allResults: [{ fitness_json: { min_notional_rejections: evidence } }] })
  render(<ProgressPanel />)
  expect(screen.queryByText(/Entradas rechazadas por mínimo nocional/)).not.toBeInTheDocument()
})
