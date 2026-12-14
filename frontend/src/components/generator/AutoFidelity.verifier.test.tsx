import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import RunHistory from './RunHistory'
import ProgressPanel from './ProgressPanel'
import ResultsTable from './ResultsTable'
import DetailPanel from './DetailPanel'
import LLMTopPanel from './LLMTopPanel'
import LLMReasoningPanel from './LLMReasoningPanel'
const autoCss = readFileSync('src/components/generator/results/AutoResults.css', 'utf8')
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getInitialState()
const set = (state: object) => useGeneratorStore.setState({ ...initial, ...state }, true)
afterEach(() => { cleanup(); set({}); vi.unstubAllGlobals() })
const legacy = { run_id: 'gen_1797202612593745300', status: 'completed', mode: 'manual', run_type: 'manual', launch_mode: 'auto', total_tested: 10, total_passed: 0, total_failed: 10, elapsed_seconds: 87.29, date_from: '2026-09-01', date_to: '2026-09-30', backtest_mode: 'precise' }
const data = { id: 21, run_id: 'llm_probe', strategy_name: 'Test Winner', result_class: 'SCREENING', direction: 'LONG', timeframe: '5m', passes_filters: 1, total_trades: 2, profit_factor: 0, win_rate: 0, max_drawdown_pct: 0, ret_dd_ratio: 0, stagnation_pct: 0, net_profit: 0, fitness_score: 0, yaml_content: 'name: Test Winner', fitness_json: {} }
const mockFetch = (strategies: any[] = [data], detail: any = data) => {
  const fetch = vi.fn(async (url: string) => {
    if (url.endsWith('?passed_only=false')) return { ok: true, json: async () => strategies }
    if (url.endsWith(`/strategies/${detail.id}`)) return { ok: true, json: async () => detail }
    if (/\/(search-risk|research)$/.test(url)) return { ok: false }
    throw new Error(`Unexpected request: ${url}`)
  })
  vi.stubGlobal('fetch', fetch)
  return fetch
}

it('S3 puts only explicit AUTO rows in AUTO, not true MANUAL with a gen_ prefix', () => {
  set({ loadHistory: vi.fn(), runHistory: [legacy, { ...legacy, run_id: 'fresh_auto', run_type: 'auto', launch_mode: undefined }, { ...legacy, run_id: 'gen_manual_old', launch_mode: 'manual' }] })
  render(<RunHistory embedded />)
  const mode = (id: string) => within(screen.getByRole('button', { name: id }).closest('tr')!)
  expect.soft(mode('gen_manual_old').getByText(/Modo: MANUAL/)).toBeVisible()
  expect.soft(mode('fresh_auto').queryByText(/Modo: AUTO/)).toBeVisible()
  expect.soft(mode(legacy.run_id).queryByText(/Modo: AUTO/)).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'AUTO', exact: true }))
  expect.soft(screen.queryByRole('button', { name: legacy.run_id })).toBeVisible()
  expect(screen.queryByRole('button', { name: 'gen_manual_old' })).not.toBeInTheDocument()
})

it('S4 opens the historical AUTO record through the actual store loader, not stale WS state', async () => {
  const fetch = mockFetch([{ ...data, id: 27, passes_filters: 0 }])
  set({ runId: 'stale', runType: 'manual', status: 'stopped', progress: { elapsed_seconds: 0, total_strategies: 1 }, runHistory: [legacy], loadHistory: vi.fn() })
  const { container } = render(<><RunHistory embedded /><ProgressPanel /></>)
  fireEvent.click(screen.getByRole('button', { name: legacy.run_id }))
  await waitFor(() => expect(useGeneratorStore.getState().selectedRunId).toBe(legacy.run_id))
  expect(fetch).toHaveBeenCalledWith(`/api/generator/runs/${legacy.run_id}/strategies?passed_only=false`)
  expect.soft(screen.queryByText('GENERADOR AUTO')).toBeVisible()
  expect.soft(container.querySelector('.auto-live-header')).toHaveTextContent('Completada')
  expect.soft(container.querySelector('.auto-live-header')).toHaveTextContent('Transcurrido: 1m 27s')
  expect.soft(container.querySelector('.auto-live-count')).toHaveTextContent(/^10 testeadas$/)
  expect.soft(screen.getByText('Generadas: Sin datos · requiere backend')).toBeVisible()
  expect.soft(screen.getByText('0 de 10 testeadas pasaron los filtros')).toBeVisible()
  expect.soft(container.querySelector('.auto-live-breakdown')).toHaveTextContent(/Pasaron\s*0.*Fallaron\s*10/)
  expect.soft(screen.queryByText('2026-09-01 → 2026-09-30')).toBeVisible()
  expect(container).not.toHaveTextContent(/BACKTEST MANUAL|DETENIDO|1\s*TOTAL|Transcurrido: 0s/)
})

it.each([['pending', 'Generando'], ['running', 'Generando'], ['in_progress', 'Generando'], ['backtesting', 'Generando'], ['completed', 'Completada'], ['stopped', 'Detenida'], ['error', 'Fallida']])('S5 localizes AUTO %s to %s', (status, label) => {
  set({ runId: 'gen_live', runType: 'auto', status, progress: { tested: 3, total_strategies: 10 }, notificationSoundEnabled: false })
  render(<ProgressPanel />)
  const header = within(screen.getByRole('region', { name: 'Estado de la corrida' }))
  expect(header.getByText(label, { exact: true })).toBeVisible()
})

const zero = { ...data, id: 31, strategy_name: 'No screening trades', total_trades: 0, stagnation_pct: 100,
  fitness_json: { replay_approval: { verdict: 'REJECTED', checks: [{ filter: 'min_trades', observed: 0, required: 1, comparison: '>=', passed: false }, { filter: 'min_profit_factor', observed: 0, required: 1, comparison: '>=', passed: false }] } } }
const zeroReplay = { ...zero, id: 32, strategy_name: 'No replay trades', result_class: 'VALIDATED' }
const realReplay = { ...data, id: 33, strategy_name: 'Real replay zeros', result_class: 'VALIDATED' }

it('S6 and S7 use the real AUTO detail flow, distinguish replay/cribado and retain actions and gate', async () => {
  mockFetch([], zero)
  const rows = [zero, zeroReplay, realReplay]
  set({ results: rows, allResults: rows, runId: 'gen_auto', selectedRunId: 'gen_auto', runType: 'auto', status: 'completed' })
  render(<div className="gen-theme"><ResultsTable /></div>)
  const row = (name: string) => within(screen.getByText(name, { exact: true }).closest('tr')!)
  const cribado = row(zero.strategy_name)
  const replay = row(zeroReplay.strategy_name)
  expect.soft(cribado.queryAllByTitle('sin trades')).toHaveLength(5)
  expect.soft(replay.queryAllByTitle('sin trades')).toHaveLength(5)
  expect.soft(cribado.getAllByRole('cell')[6]).toHaveTextContent(/^0$/)
  expect.soft(replay.getAllByRole('cell')[14]).toHaveTextContent(/^0$/)
  expect.soft(row(realReplay.strategy_name).getAllByRole('cell')[11]).toHaveTextContent(/^0,00$/)
  expect.soft(cribado.getByRole('button', { name: 'Save', exact: true })).toBeDisabled()
  expect.soft(replay.getByRole('button', { name: 'Save', exact: true })).toBeDisabled()
  expect.soft(row(realReplay.strategy_name).getByRole('button', { name: 'Save', exact: true })).toBeEnabled()
  for (const name of ['View', 'YAML', 'Trades', 'Validate fresh']) expect(cribado.getByRole('button', { name, exact: true })).toBeEnabled()
  expect.soft(screen.getByText('VALIDAR TOP')).toBeVisible()
  expect.soft(screen.getByRole('button', { name: 'Validate finalists' })).toBeEnabled()
  expect.soft(screen.getByRole('table').querySelector('.gen-results-sticky-identity')).not.toBeNull()
  expect.soft(autoCss).toMatch(/\.auto-results-grid[^\n{]*\.gen-results-sticky-identity\s*\{[^}]*position:sticky;\s*left:0/)
  expect.soft(autoCss).toMatch(/\.auto-results-grid[^\n{]*\.auto-results-actions\s*\{[^}]*position:sticky;\s*right:0/)
  expect.soft(autoCss).toMatch(/\.auto-results-grid\s*\{[^}]*font-size:13px[^}]*font-family:system-ui/)
  fireEvent.click(cribado.getByRole('button', { name: 'View', exact: true }))
  const detail = await screen.findByRole('region', { name: 'Cribado (aproximado)' })
  expect.soft(within(detail).queryAllByTitle('sin trades')).toHaveLength(5)
  expect.soft(detail).toHaveTextContent('0,000')
  const comparison = within(screen.getByRole('table', { name: 'Comparación de métricas' }))
  expect.soft(within(comparison.getByRole('row', { name: /Profit factor/ })).queryAllByTitle('sin trades')).toHaveLength(2)
  expect(screen.getByRole('button', { name: 'Save en Prod' })).toBeDisabled()
})

it('S6 differentiates LLMTopPanel, LLMReasoningPanel and default DetailPanel DOM on a two-trade strategy', async () => {
  mockFetch()
  const iteration = { ...data, strategy_id: data.id, iteration_number: 1, outcome: 'pass' }
  set({ runId: data.run_id, runType: 'llm', llmIterations: [iteration] })
  const top = render(<LLMTopPanel classicPreview />)
  fireEvent.click(screen.getByRole('button', { name: `Ver detalle de ${data.strategy_name}` }))
  expect(await screen.findByRole('heading', { name: data.strategy_name })).toBeVisible()
  const emit = (label: string, html: string) => console.log(`DOM ${label} ${createHash('sha256').update(html.replace(/«r[0-9a-z]+»/g, 'react-id')).digest('hex')}`)
  emit('LLMTopPanel', top.container.innerHTML)
  cleanup()
  const reasoning = render(<LLMReasoningPanel iteration={iteration} />)
  await screen.findByRole('button', { name: 'Guardar estrategia' })
  expect(reasoning.container).toHaveTextContent('Profit Factor0,00')
  emit('LLMReasoningPanel', reasoning.container.innerHTML)
  cleanup()
  const detail = render(<DetailPanel strategy={data} />)
  expect(within(screen.getByRole('region', { name: 'Cribado (aproximado)' })).getByText('Profit Factor').parentElement).toHaveTextContent('Profit Factor0,00')
  emit('DetailPanel', detail.container.innerHTML)
})


it('S6 does not present undefined observed PF as 0,00 in the AUTO Replay receipt', () => {
  render(<DetailPanel auto strategy={zero} />)
  const receipt = within(screen.getByTestId('replay-approval'))
  const pf = within(receipt.getByRole('row', { name: /Profit factor/i })).getAllByRole('cell')
  expect.soft(pf[1]).toHaveTextContent(/^—$/)
  expect(pf[3]).toHaveTextContent(/^1,00$/)
})

it('S6 does not fabricate a zero trade count for an AUTO row whose count is unknown', () => {
  const unknown = { ...data, total_trades: null }
  set({ results: [unknown], allResults: [unknown], runType: 'auto', status: 'completed' })
  render(<ResultsTable />)
  const cells = within(screen.getByText(unknown.strategy_name).closest('tr')!).getAllByRole('cell')
  expect.soft(cells[6]).toHaveTextContent(/^—$/)
  cleanup()
  render(<DetailPanel auto strategy={unknown} />)
  expect(within(screen.getByRole('region', { name: 'Cribado (aproximado)' })).getByText('Trades').parentElement).toHaveTextContent('Trades—')
})
