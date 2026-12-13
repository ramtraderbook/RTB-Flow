import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import LLMTopPanel from './LLMTopPanel'
import LLMReasoningPanel from './LLMReasoningPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'
import { validateWithFreshReplay } from '../../utils/freshReplayValidation'
import { resetReplayValidations } from '../../utils/replayValidationStore'

vi.mock('../../utils/freshReplayValidation', async (original) => ({
  ...await original<typeof import('../../utils/freshReplayValidation')>(),
  validateWithFreshReplay: vi.fn(),
}))

const candidate = { strategy_id: 42, strategy_name: 'Alpha', rank: 1 }
const detail = { id: 42, run_id: 'run-a', strategy_name: 'Alpha', yaml_content: 'name: Alpha', metrics: { profit_factor: 1.25 }, equity_curve_json: [], exit_reasons_json: {} }

describe('shortlist actions', () => {
  it('labels an empty shortlist as Cribado candidates', () => {
    render(<LLMTopPanel topResults={[]} />)
    expect(screen.getByText('Sin candidatas de Cribado aún.')).toBeInTheDocument()
    expect(screen.getByRole('table').closest('.gen-results-card')).toHaveClass('gen-results-card-empty')
  })
  beforeEach(() => {
    resetReplayValidations()
    useGeneratorStore.setState({ runType: 'milestone', runId: 'run-a', toast: null })
    vi.mocked(validateWithFreshReplay).mockReset()
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => detail })))
  })

  it('keeps detail in the preview column and preserves sticky table anchors', async () => {
    render(<LLMTopPanel topResults={[candidate]} />)
    const preview = screen.getByRole('complementary', { name: 'Vista previa de candidata' })
    expect(preview).toHaveClass('llm-results-preview-empty')
    const table = screen.getByRole('table', { name: 'Estrategias' })
    expect(within(table).getByRole('columnheader', { name: 'Rango / estrategia' })).toHaveClass('gen-results-sticky-identity')
    expect(within(table).getAllByRole('columnheader', { name: 'Acciones' }).every(cell => cell.classList.contains('gen-results-sticky-actions'))).toBe(true)
    const row = within(table).getByText(/#1/).closest('tr')!
    expect(row.cells[0]).toHaveClass('gen-results-sticky-identity')
    expect(row.cells[9]).toHaveClass('gen-results-sticky-actions')
    fireEvent.click(screen.getByRole('button', { name: 'Ver detalle de Alpha' }))
    expect(screen.getByRole('complementary', { name: 'Vista previa de candidata' })).toBe(preview)
    expect(preview).not.toHaveClass('llm-results-preview-empty')
    expect(await within(preview).findByRole('tab', { name: 'Resumen' })).toBeInTheDocument()
    expect(within(preview).getByText('Métricas')).toBeInTheDocument()
    expect(table).toBeInTheDocument()
  })

  it('shows milestone outcomes and filters by state', () => {
    render(<LLMTopPanel topResults={[
      { strategy_id: 1, strategy_name: 'Valid', rank: 1 },
      { strategy_id: 2, strategy_name: 'Rejected', rank: 2 },
      { strategy_id: 3, strategy_name: 'Pending', rank: 3 },
    ]} milestoneStatus={{ candidate: { strategy_id: 1 }, attempts: [{ rank: 2, status: 'REJECTED', receipt: { reason: 'PF 0,17 < 1,00' } }] }} />)
    const table = within(screen.getByRole('table'))
    expect(table.getByText('Validada')).toBeInTheDocument()
    expect(table.getByText('Rechazada')).toBeInTheDocument()
    expect(table.getByText('PF 0,17 < 1,00')).toBeInTheDocument()
    expect(table.getByText('Lista corta')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Estado'), { target: { value: 'Rechazada' } })
    expect(screen.getByText('Rejected')).toBeInTheDocument()
    expect(screen.queryByText('Valid')).not.toBeInTheDocument()
    expect(screen.queryByText('Pending')).not.toBeInTheDocument()
  })

  it('renders sourced milestone metrics separately from Replay and labels missing values', () => {
    render(<LLMTopPanel topResults={[candidate]} milestoneStatus={{ shortlist: [{ ...candidate, direction: 'LONG', profit_factor: 1.3, win_rate: 45.2, max_drawdown_pct: 6.5, total_trades: 20, fitness_score: 0.7, replay_pf: 1.12 }] }} />)
    const table = within(screen.getByRole('table'))
    expect(table.getByText('LONG')).toBeInTheDocument()
    expect(table.getByText('1,30')).toBeInTheDocument()
    expect(table.getByText('45,2%')).toBeInTheDocument()
    expect(table.getByText('6,5%')).toBeInTheDocument()
    expect(table.getByText('20')).toBeInTheDocument()
    expect(table.getByText('0,700')).toBeInTheDocument()
    expect(table.getByText('1,12')).toBeInTheDocument()
    expect(table.getByRole('columnheader', { name: 'PF Replay' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ver detalle de Alpha' })).toHaveTextContent('Ver detalle')
  })

  it.each([
    ['Validada', { candidate: { strategy_id: 42 } }],
    ['Rechazada', { attempts: [{ rank: 1, status: 'REJECTED', receipt: { reason: 'PF insuficiente' } }] }],
    ['Lista corta', {}],
  ])('shows %s in detail and returns to results', async (badge, milestoneStatus) => {
    render(<LLMTopPanel topResults={[{ ...candidate, direction: 'LONG', timeframe: '5m' }]} milestoneStatus={milestoneStatus} />)
    fireEvent.click(screen.getByRole('button', { name: 'Ver detalle de Alpha' }))
    const back = await screen.findByRole('button', { name: '← Volver a resultados' })
    const header = back.closest('header')!
    expect(within(header).getByText(badge)).toBeInTheDocument()
    expect(within(header).getByText('LONG')).toBeInTheDocument()
    expect(within(header).getByText('5m')).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Cribado (aproximado)' })).toHaveTextContent('aprox. (Cribado)')
    fireEvent.click(screen.getByRole('tab', { name: 'Aprobación y riesgo' }))
    expect(screen.getByRole('region', { name: 'Replay Nautilus (fresco)' })).toHaveTextContent('PF Replay')
    expect(screen.getByRole('button', { name: 'Guardar estrategia' })).toBeInTheDocument()
    expect(within(header).getByRole('button', { name: 'Validar con Replay completo' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ver operaciones' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: 'YAML' }))
    const yaml = screen.getByRole('tabpanel', { name: 'YAML' })
    expect(within(yaml).getByRole('button', { name: 'Copiar' })).toBeInTheDocument()
    expect(within(yaml).getByRole('button', { name: 'Descargar YAML' })).toBeInTheDocument()
    fireEvent.click(back)
    expect(screen.queryByRole('button', { name: '← Volver a resultados' })).not.toBeInTheDocument()
  })

  it('shows rejected bounded Replay metrics without replacing the rejection', async () => {
    const row = { ...candidate, replay_pf: 0, replay_trades: 0 }
    render(<LLMTopPanel topResults={[candidate]} milestoneStatus={{ shortlist: [row], attempts: [{ rank: 1, status: 'REJECTED', receipt: { reason: 'insuficiente', verified_receipt: { metrics: { profit_factor: 1.2, profit_factor_haircut: 0, total_trades: 0 } } } }] }} />)
    expect(screen.getByText('insuficiente')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Ver detalle de Alpha' }))
    fireEvent.click(await screen.findByRole('tab', { name: 'Aprobación y riesgo' }))
    const evidence = screen.getByRole('region', { name: 'Replay Nautilus (fresco)' })
    expect(evidence).toHaveTextContent('PF Replay: 1,20')
    expect(evidence).toHaveTextContent('Trades Replay: 0')
    expect(evidence).toHaveTextContent('PF ajustado por costes / haircut: 0,00')
    expect(evidence).toHaveTextContent('Veredicto milestone: Rechazada · insuficiente')
  })

  it('renders projected loss-free rejected evidence without approval', async () => {
    const row = { ...candidate, result_class: 'SCREENING', replay_status: 'REJECTED', replay_reason: 'fresh_replay_below_targets: trades 2 < 5', replay_metrics: { profit_factor: 'Infinity', profit_factor_haircut: 'Infinity', total_trades: 2 }, replay_pf: 'Infinity', replay_trades: 2 }
    render(<LLMTopPanel topResults={[candidate]} milestoneStatus={{ shortlist: [row] }} />)
    expect(within(screen.getByRole('table')).getByText('∞')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Ver detalle de Alpha' }))
    fireEvent.click(await screen.findByRole('tab', { name: 'Aprobación y riesgo' }))
    const evidence = screen.getByRole('region', { name: 'Replay Nautilus (fresco)' })
    expect(evidence).toHaveTextContent('PF Replay: ∞')
    expect(evidence).toHaveTextContent('PF ajustado por costes / haircut: ∞')
    expect(evidence).toHaveTextContent('Trades Replay: 2')
    expect(evidence).toHaveTextContent('Rechazada')
  })

  it('does not use bound receipt fallback when no projection is supplied', async () => {
    render(<LLMTopPanel topResults={[candidate]} milestoneStatus={{ attempts: [{ rank: 1, strategy_id: 42, expected_binding: { yaml_sha256: 'a' }, status: 'REJECTED', receipt: { verified_receipt: { metrics: { profit_factor: 3 } } } }] }} />)
    fireEvent.click(screen.getByRole('button', { name: 'Ver detalle de Alpha' }))
    fireEvent.click(await screen.findByRole('tab', { name: 'Aprobación y riesgo' }))
    const evidence = screen.getByRole('region', { name: 'Replay Nautilus (fresco)' })
    expect(evidence).toHaveTextContent('PF Replay: —')
  })

  it('uses the server projection even when an old receipt conflicts', async () => {
    const row = { ...candidate, replay_status: 'REJECTED', replay_reason: 'servidor', replay_metrics: { profit_factor: 0, total_trades: 0 }, replay_pf: 0 }
    render(<LLMTopPanel topResults={[candidate]} milestoneStatus={{ shortlist: [row], attempts: [{ rank: 1, status: 'ACCEPTED', receipt: { metrics: { profit_factor: 9 } } }] }} />)
    expect(screen.getByText('servidor')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Ver detalle de Alpha' }))
    fireEvent.click(await screen.findByRole('tab', { name: 'Aprobación y riesgo' }))
    const evidence = screen.getByRole('region', { name: 'Replay Nautilus (fresco)' })
    expect(evidence).toHaveTextContent('PF Replay: 0,00')
    expect(evidence).toHaveTextContent('Veredicto milestone: Rechazada')
  })

  it('treats null projection as authoritative over old rejected receipts', async () => {
    const row = { ...candidate, replay_status: null, replay_reason: null, replay_metrics: null, replay_pf: null, replay_trades: null }
    render(<LLMTopPanel topResults={[candidate]} milestoneStatus={{ shortlist: [row], attempts: [{ rank: 1, status: 'REJECTED', receipt: { reason: 'viejo', metrics: { profit_factor: 9 } } }] }} />)
    expect(screen.queryByText('viejo')).not.toBeInTheDocument()
    expect(within(screen.getByRole('table')).getByText('Lista corta')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Ver detalle de Alpha' }))
    fireEvent.click(await screen.findByRole('tab', { name: 'Aprobación y riesgo' }))
    const evidence = screen.getByRole('region', { name: 'Replay Nautilus (fresco)' })
    expect(evidence).toHaveTextContent('PF Replay: —')
    expect(evidence).not.toHaveTextContent('9,00')
  })

  it('does not attach a foreign strategy rejection at the same rank', () => {
    render(<LLMTopPanel topResults={[candidate]} milestoneStatus={{ attempts: [{ rank: 1, strategy_id: 43, run_id: 'run-a', attempt_no: 1, status: 'REJECTED', receipt: { reason: 'otra estrategia', metrics: { profit_factor: 8 } } }] }} />)
    expect(screen.queryByText('otra estrategia')).not.toBeInTheDocument()
    expect(within(screen.getByRole('table')).getByText('Lista corta')).toBeInTheDocument()
  })

  it('explains absent API fields', () => {
    render(<LLMTopPanel topResults={[candidate]} />)
    expect(screen.getAllByTitle('no informado por la API').length).toBeGreaterThan(0)
  })

  it('explains legacy unlinked rows and allows explicit individual strategy lookup', async () => {
    useGeneratorStore.setState({ runType: 'llm', llmIterations: Array.from({ length: 6 }, (_, id) => ({ id, run_id: 'run-a', outcome: 'pass', passes_filters: 1, strategy_id: null })) })
    vi.mocked(fetch).mockImplementation(async (url) => String(url).includes('/runs/') ? ({ ok: false, status: 404 } as Response) : ({ ok: true, json: async () => detail } as Response))
    render(<LLMTopPanel topResults={Array.from({ length: 5 }, (_, id) => ({ strategy_id: id + 42, strategy_name: `Top ${id}` }))} />)
    expect(screen.getByText(/vínculo.*no disponible/i)).toBeInTheDocument()
    expect(screen.queryByText('Sin candidatas de Cribado aún.')).not.toBeInTheDocument()
    expect(screen.queryByRole('table')).not.toBeInTheDocument()
    fireEvent.change(screen.getByLabelText(/ID de estrategia/i), { target: { value: '42' } })
    fireEvent.click(screen.getByRole('button', { name: /buscar estrategia/i }))
    expect(await screen.findByRole('button', { name: 'Guardar estrategia' })).toBeInTheDocument()
  })

  it.each([200, 404])('rejects foreign legacy lookup with list HTTP %s', async (status) => {
    useGeneratorStore.setState({ runType: 'llm', runId: 'old', llmIterations: [{ id: 1, run_id: 'old', outcome: 'pass', strategy_id: null }] })
    const fetcher = vi.fn(async (url: string, options?: RequestInit) => {
      if (String(url).includes('/runs/')) return status === 200 ? { ok: true, json: async () => [{ id: 42, strategy_name: 'Own' }] } as Response : { ok: false, status: 404 } as Response
      return { ok: true, json: async () => ({ id: 13, run_id: 'foreign', strategy_name: 'Foreign secret', yaml_content: 'foreign yaml' }) } as Response
    })
    vi.stubGlobal('fetch', fetcher)
    render(<LLMTopPanel />)
    await screen.findByText(status === 200 ? /Estrategias guardadas de la corrida/ : /Listado completo de estrategias no disponible/)
    fireEvent.change(screen.getByLabelText('ID de estrategia'), { target: { value: '13' } })
    fireEvent.click(screen.getByRole('button', { name: 'Buscar estrategia' }))
    expect(await screen.findByText(/detalle.*no disponible/i)).toBeInTheDocument()
    expect(screen.queryByText('Foreign secret')).not.toBeInTheDocument()
    expect(screen.queryByText('foreign yaml')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /guardar estrategia|validar con replay|YAML|ver operaciones/i })).not.toBeInTheDocument()
    expect(fetcher.mock.calls.filter(([, options]) => options?.method === 'POST')).toHaveLength(0)
    expect(validateWithFreshReplay).not.toHaveBeenCalled()
  })

  it('accepts a listed same-run strategy and rejects an unlisted same-run ID', async () => {
    useGeneratorStore.setState({ runType: 'llm', runId: 'run-a', llmIterations: [{ id: 1, run_id: 'run-a', outcome: 'pass', strategy_id: null }] })
    const fetcher = vi.fn(async (url: string) => String(url).includes('/runs/') ? ({ ok: true, json: async () => [{ id: 42, strategy_name: 'Alpha' }] } as Response) : ({ ok: true, json: async () => ({ ...detail, id: String(url).includes('/43') ? 43 : 42 }) } as Response))
    vi.stubGlobal('fetch', fetcher)
    render(<LLMTopPanel />)
    fireEvent.click(await screen.findByRole('button', { name: 'Ver detalle de Alpha' }))
    expect(await screen.findByRole('button', { name: 'Guardar estrategia' })).toBeEnabled()
    expect(screen.getByRole('button', { name: 'Validar con Replay completo' })).toBeEnabled()
    fireEvent.change(screen.getByLabelText('ID de estrategia'), { target: { value: '43' } })
    fireEvent.click(screen.getByRole('button', { name: 'Buscar estrategia' }))
    expect(screen.getByText(/detalle.*no disponible/i)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Guardar estrategia' })).not.toBeInTheDocument()
    expect(fetcher).not.toHaveBeenCalledWith('/api/generator/strategies/43')
  })

  it('distinguishes empty from iteration error', () => {
    useGeneratorStore.setState({ runType: 'llm', llmIterations: [], llmIterationsError: null })
    const view = render(<LLMTopPanel />)
    expect(screen.getByText('Sin candidatas de Cribado aún.')).toBeInTheDocument()
    act(() => useGeneratorStore.setState({ llmIterationsError: 'HTTP 503' }))
    expect(screen.getByRole('alert')).toHaveTextContent('cantidad de candidatas no disponible')
    expect(screen.queryByText('Sin candidatas de Cribado aún.')).not.toBeInTheDocument()
    view.unmount()
    useGeneratorStore.setState({ llmIterationsError: null })
  })

  it('offers the complete saved source in nonfinancial order', async () => {
    useGeneratorStore.setState({ runType: 'llm', llmIterations: [{ id: 1, run_id: 'run-a', outcome: 'pass', strategy_id: null }], llmIterationsError: null })
    vi.mocked(fetch).mockImplementation(async (url) => String(url).includes('/runs/') ? ({ ok: true, json: async () => [{ id: 8, strategy_name: 'B' }, { id: 2, strategy_name: 'A' }] } as Response) : ({ ok: true, json: async () => detail } as Response))
    render(<LLMTopPanel />)
    expect(await screen.findByText(/Estrategias guardadas de la corrida/)).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: /Ver detalle de/ }).map(b => b.textContent)).toEqual(['Ver detalle de A', 'Ver detalle de B'])
  })

  it('shows classic rows as approximate screening', () => {
    useGeneratorStore.setState({ runType: 'llm', llmIterations: [{ ...candidate, id: 1, run_id: 'run-a', passes_filters: 1, outcome: 'pass' }] })
    render(<LLMTopPanel topResults={[]} />)
    expect(within(screen.getByRole('table')).getAllByText('Cribado aprox.')).toHaveLength(2)
  })

  it('orders classic candidates chronologically rather than by fitness', () => {
    useGeneratorStore.setState({ runType: 'llm', llmIterations: [
      { id: 1, run_id: 'run-a', strategy_id: 1, passes_filters: 1, outcome: 'pass', strategy_name: 'Later', iteration: 9, fitness_score: 9 },
      { id: 2, run_id: 'run-a', strategy_id: 2, passes_filters: 1, outcome: 'pass', strategy_name: 'Earlier', iteration: 2, fitness_score: 1 },
    ] })
    render(<LLMTopPanel topResults={[]} />)
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Orden de estrategias' }))
    expect(screen.getByText(/Orden por iteración \(no financiero\)/)).toBeInTheDocument()
    expect(screen.getByRole('tooltip')).toHaveTextContent('2 candidatas con estrategia en iteraciones · Orden por iteración (no financiero); Cribado solo prefiltra y no constituye aprobación financiera.')
    fireEvent.blur(screen.getByRole('button', { name: 'Ayuda: Orden de estrategias' }))
    expect(screen.getAllByRole('row').slice(2).map(row => row.textContent)).toEqual([
      expect.stringContaining('Earlier'), expect.stringContaining('Later'),
    ])
  })

  it('does not show a previous milestone candidate in the next shortlist', async () => {
    const view = render(<LLMTopPanel topResults={[candidate]} />)
    fireEvent.click(screen.getByRole('button', { name: 'Ver detalle de Alpha' }))
    expect(await screen.findByRole('button', { name: /volver a resultados/i })).toBeVisible()
    view.rerender(<LLMTopPanel topResults={[{ strategy_id: 43, strategy_name: 'Beta', rank: 1 }]} />)
    expect(screen.getByRole('button', { name: 'Ver detalle de Beta' })).toBeVisible()
    expect(screen.queryByRole('button', { name: /volver a resultados/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Guardar estrategia' })).not.toBeInTheDocument()
  })

  it('clears selected detail when switching runs even if the id repeats', async () => {
    render(<LLMTopPanel topResults={[candidate]} />)
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    expect(await screen.findByRole('button', { name: '← Volver a resultados' })).toBeInTheDocument()
    act(() => useGeneratorStore.setState({ runId: 'run-b' }))
    expect(screen.queryByRole('button', { name: '← Volver a resultados' })).not.toBeInTheDocument()
  })

  it('hides detail when its selected row is filtered out', async () => {
    render(<LLMTopPanel topResults={[{ ...candidate, direction: 'LONG' }]} />)
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    expect(await screen.findByRole('button', { name: '← Volver a resultados' })).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Dirección'), { target: { value: 'SHORT' } })
    expect(screen.queryByRole('button', { name: '← Volver a resultados' })).not.toBeInTheDocument()
  })

  it('shows the shortlist order in a filterable strategies table', () => {
    const rows = [
      { ...candidate, strategy_name: 'Alpha', direction: 'LONG', metrics: { profit_factor: 0.8 } },
      { strategy_id: 43, strategy_name: 'Beta', direction: 'SHORT', metrics: { profit_factor: 1.8 } },
    ]
    render(<LLMTopPanel topResults={rows} />)
    expect(screen.queryByText(/Cribado solo prefiltra y no constituye aprobación financiera/)).not.toBeInTheDocument()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Orden de estrategias' }))
    expect(screen.getByText(/Orden de la lista corta/)).toBeInTheDocument()
    expect(screen.getByRole('tooltip')).toHaveTextContent('Orden de la lista corta; Cribado solo prefiltra y no constituye aprobación financiera.')
    fireEvent.blur(screen.getByRole('button', { name: 'Ayuda: Orden de estrategias' }))
    expect(screen.getByRole('table', { name: /estrategias/i })).toBeInTheDocument()
    expect(screen.getAllByRole('row').slice(2).map(row => row.textContent)).toEqual([
      expect.stringContaining('Alpha'), expect.stringContaining('Beta'),
    ])
    fireEvent.change(screen.getByLabelText('Dirección'), { target: { value: 'SHORT' } })
    expect(screen.queryByText('Alpha')).not.toBeInTheDocument()
    expect(screen.getByText('Beta')).toBeInTheDocument()
  })

  it('loads persisted detail and keeps the original run identity across navigation without duplicate Replay', async () => {
    let finish: (value: any) => void = () => {}
    vi.mocked(validateWithFreshReplay).mockImplementation(() => new Promise((resolve) => { finish = resolve }))
    render(<LLMTopPanel topResults={[candidate]} />)
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    const metricsHelp = await screen.findByRole('button', { name: 'Ayuda: Métricas del Cribado' })
    expect(screen.queryByText('Métricas del Cribado aproximadas; no constituyen aprobación financiera.')).not.toBeInTheDocument()
    fireEvent.focus(metricsHelp)
    expect(await screen.findByText('Métricas del Cribado aproximadas; no constituyen aprobación financiera.')).toBeInTheDocument()
    fireEvent.blur(metricsHelp)
    expect(fetch).toHaveBeenCalledWith('/api/generator/strategies/42')
    fireEvent.click(screen.getByRole('button', { name: 'Validar con Replay completo' }))
    expect(validateWithFreshReplay).toHaveBeenCalledWith(expect.objectContaining({ strategyId: 42, runId: 'run-a' }))
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    expect(await screen.findByRole('button', { name: 'Validar con Replay completo' })).toBeDisabled()
    expect(validateWithFreshReplay).toHaveBeenCalledTimes(1)
    finish({ freshRunId: 'fresh', replayApproval: { verdict: 'APPROVED', checks: [] } })
    expect(await screen.findByText('APROBADA · Replay completo')).toBeInTheDocument()
  })

  it('preserves classic selection even when the iteration has a strategy id', () => {
    const iteration = { ...candidate, id: 1, run_id: 'run-a', passes_filters: 1, outcome: 'pass' }
    useGeneratorStore.setState({ runType: 'llm', llmIterations: [iteration] })
    const select = vi.fn()
    render(<LLMTopPanel topResults={[]} onSelectIteration={select} />)
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    expect(select).toHaveBeenCalledWith(expect.objectContaining(iteration))
    expect(fetch).not.toHaveBeenCalled()
  })

  it('saves the persisted iteration strategy with the existing API and feedback', async () => {
    vi.mocked(fetch).mockImplementation(async (url) => {
      if (String(url).endsWith('/search-risk')) return { ok: false, status: 503 } as Response
      if (String(url).endsWith('/save')) return { ok: true, json: async () => ({ path: 'strategy.yaml' }) } as Response
      return { ok: true, json: async () => detail } as Response
    })
    render(<LLMReasoningPanel iteration={{ ...candidate, run_id: 'run-a', outcome: 'pass' }} />)
    fireEvent.click(await screen.findByRole('button', { name: /guardar estrategia/i }))
    await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/generator/strategies/42/save', { method: 'POST' }))
    await waitFor(() => expect(useGeneratorStore.getState().toast?.msg).toContain('strategy.yaml'))
    expect(vi.mocked(fetch).mock.calls.filter(([url]) => !String(url).endsWith('/search-risk') && !String(url).endsWith('/research'))).toHaveLength(2)
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Riesgo de búsqueda' }))
    expect(screen.getByText('Riesgo de búsqueda: sin evidencia disponible.')).toBeInTheDocument()
  })

  it('never saves a rejected strategy and explains unavailable detail', async () => {
    let unavailable = false
    vi.mocked(fetch).mockImplementation(async (url) => {
      if (String(url).endsWith('/search-risk')) return { ok: false, status: 503 } as Response
      if (unavailable) return { ok: false, status: 404 } as Response
      return { ok: true, json: async () => ({ ...detail, fitness_json: { replay_approval: { verdict: 'REJECTED', checks: [] } } }) } as Response
    })
    const view = render(<LLMTopPanel topResults={[candidate]} />)
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    expect(await screen.findByText('RECHAZADA · Replay completo')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /guardar/i })).toBeDisabled()
    expect(vi.mocked(fetch).mock.calls.filter(([url]) => !String(url).endsWith('/search-risk') && !String(url).endsWith('/research'))).toHaveLength(1)
    fireEvent.click(screen.getByRole('tab', { name: 'Aprobación y riesgo' }))
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Riesgo de búsqueda' }))
    expect(screen.getByText('Riesgo de búsqueda: sin evidencia disponible.')).toBeInTheDocument()
    view.unmount()
    unavailable = true
    render(<LLMTopPanel topResults={[candidate]} />)
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/no.*disponible/i))
    expect(screen.queryByRole('button', { name: /validar con replay/i })).not.toBeInTheDocument()
    expect(vi.mocked(fetch).mock.calls.filter(([url]) => !String(url).endsWith('/search-risk') && !String(url).endsWith('/research'))).toHaveLength(2)
  })
})
