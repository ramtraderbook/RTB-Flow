/**
 * Batch top-N validation (ResultsTable) — Option C manual path.
 *
 * Verifies the "Validar finalistas" control validates the top-N SCREENING rows
 * (current sort order) SEQUENTIALLY, reusing the per-row fresh-replay+promote
 * flow, and reports a summary. Backend gate behavior is mocked at fetch level.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import ResultsTable from './ResultsTable'

vi.mock('../../hooks/useGenerator', () => ({
  useGeneratorStore: vi.fn(),
}))

function _row(id, name, fitness, result_class = 'SCREENING') {
  return {
    id,
    strategy_name: name,
    direction: 'LONG',
    profit_factor: 1.5,
    win_rate: 52,
    max_drawdown_pct: -9,
    total_trades: 40,
    ret_dd_ratio: 1.2,
    stagnation_pct: 20,
    fitness_score: fitness,
    passes_filters: 1,
    result_class,
  }
}

function _store(results, loadRun) {
  return {
    results,
    allResults: results,
    status: 'completed',
    loading: false,
    sortKey: 'fitness_score',
    sortDir: 'desc',
    expandedId: null,
    showAllResults: false,
    runType: 'auto',
    selectedRunId: 'run_abc',
    setSort: vi.fn(),
    setExpanded: vi.fn(),
    setShowAllResults: vi.fn(),
    saveStrategy: vi.fn(),
    downloadYaml: vi.fn(),
    loadRun,
  }
}

// fetch router covering the fresh-replay + promote sequence.
function _installFetchMock(promoteCalls) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (url, opts) => {
    const u = String(url)
    const method = (opts && opts.method) || 'GET'
    if (u.includes('/api/generator/runs/run_abc')) {
      return { ok: true, json: async () => ({ date_from: '2026-03-01', date_to: '2026-03-10', initial_capital: 1000, leverage: 5 }) }
    }
    if (u.match(/\/api\/generator\/strategies\/\d+$/) && method === 'GET') {
      return { ok: true, json: async () => ({ yaml_content: 'name: x\ndirection: LONG\n' }) }
    }
    if (u.includes('/api/nautilus/backtest/run') && method === 'POST') {
      return { ok: true, json: async () => ({ run_id: 'fresh_run_1' }) }
    }
    if (u.includes('/api/nautilus/backtest/runs/') && u.includes('/status')) {
      return { ok: true, json: async () => ({ status: 'done' }) }
    }
    if (u.match(/\/api\/generator\/strategies\/\d+\/promote$/) && method === 'POST') {
      promoteCalls.push(u)
      return { ok: true, json: async () => ({ ok: true }) }
    }
    return { ok: true, json: async () => ({}) }
  })
}

describe('Batch top-N validation (ResultsTable)', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.spyOn(window, 'alert').mockImplementation(() => {})
  })

  it('keeps the selected preview and both save gates bound to the latest detail response', async () => {
    const mod = await import('../../hooks/useGenerator')
    const store = _store([_row(11, 'alpha', 0.9), _row(22, 'beta', 0.7)], vi.fn())
    const pending = {}
    vi.spyOn(globalThis, 'fetch').mockImplementation(url => new Promise(resolve => { pending[String(url).split('/').pop()] = resolve }))
    mod.useGeneratorStore.mockReturnValue(store)
    const view = render(<ResultsTable />)
    const select = id => { store.expandedId = id; view.rerender(<ResultsTable />) }
    select(11)
    select(22)
    await act(async () => pending['22']({ ok: true, json: async () => ({ id: 22, strategy_name: 'beta', yaml_content: 'name: beta', fitness_json: { replay_approval: { verdict: 'REJECTED' } } }) }))
    await act(async () => pending['11']({ ok: true, json: async () => ({ id: 11, strategy_name: 'alpha', yaml_content: 'name: alpha' }) }))
    const preview = screen.getByRole('complementary', { name: 'Vista previa de estrategia' })
    expect(within(preview).getByText('name: beta')).toBeInTheDocument()
    expect(within(preview).getByRole('button', { name: 'Save en Prod' })).toBeDisabled()
    const row = screen.getByTitle('beta').closest('tr')
    expect(within(row).getByRole('button', { name: 'Save' })).toBeDisabled()
    fireEvent.click(within(preview).getByRole('button', { name: 'Save en Prod' }))
    fireEvent.click(within(row).getByRole('button', { name: 'Save' }))
    expect(store.saveStrategy).not.toHaveBeenCalled()
  })

  it.each(['single', 'batch'])('blocks row and preview save during %s Replay', async (mode) => {
    const mod = await import('../../hooks/useGenerator')
    const store = _store([_row(11, 'alpha', 0.9)], vi.fn())
    store.expandedId = 11
    mod.useGeneratorStore.mockReturnValue(store)
    vi.spyOn(globalThis, 'fetch').mockImplementation(url => String(url).endsWith('/strategies/11')
      ? Promise.resolve({ ok: true, json: async () => ({ id: 11, strategy_name: 'alpha', yaml_content: 'name: alpha' }) })
      : new Promise(() => {}))
    render(<ResultsTable />)
    const preview = screen.getByRole('complementary', { name: 'Vista previa de estrategia' })
    await within(preview).findByText('name: alpha')
    const row = screen.getByTitle('alpha').closest('tr')
    expect(within(row).getByRole('button', { name: 'Save' })).toBeEnabled()
    expect(within(preview).getByRole('button', { name: 'Save en Prod' })).toBeEnabled()
    fireEvent.click(mode === 'single' ? within(row).getByRole('button', { name: 'Validate fresh' }) : screen.getByRole('button', { name: 'Validate finalists' }))
    expect(within(row).getByRole('button', { name: 'Save' })).toBeDisabled()
    expect(within(preview).getByRole('button', { name: 'Save en Prod' })).toBeDisabled()
    expect(store.saveStrategy).not.toHaveBeenCalled()
  })

  it('shows the batch control only when SCREENING rows + a run are present', async () => {
    const mod = await import('../../hooks/useGenerator')
    mod.useGeneratorStore.mockReturnValue(_store([_row(1, 's1', 0.8, 'LEGACY')], vi.fn()))
    render(<ResultsTable />)
    // Only LEGACY rows → no batch control.
    expect(screen.queryByTestId('batch-validate-row')).not.toBeInTheDocument()
  })

  it('validates the top-N SCREENING rows sequentially via fresh replay + promote', async () => {
    const promoteCalls = []
    _installFetchMock(promoteCalls)
    const loadRun = vi.fn()
    const mod = await import('../../hooks/useGenerator')
    // 3 SCREENING rows; topN defaults to 3.
    mod.useGeneratorStore.mockReturnValue(_store([
      _row(11, 'alpha', 0.9),
      _row(22, 'beta', 0.7),
      _row(33, 'gamma', 0.5),
    ], loadRun))

    render(<ResultsTable />)
    const row = screen.getByTestId('batch-validate-row')
    expect(row).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Validate finalists' }))

    // All 3 SCREENING rows promoted (sequential), then a single run reload.
    await waitFor(() => {
      expect(promoteCalls.length).toBe(3)
    }, { timeout: 4000 })
    expect(loadRun).toHaveBeenCalledWith('run_abc')
    // Summary alert fired.
    expect(window.alert).toHaveBeenCalled()
    const summary = window.alert.mock.calls.map((c) => String(c[0])).join('\n')
    expect(summary).toMatch(/3\/3 validadas/)
  })
})
