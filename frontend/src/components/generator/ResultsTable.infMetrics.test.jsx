/**
 * FIX B1/B2/B3 — ResultsTable metric rendering.
 *
 * B1: a strategy whose profit_factor is the API "infinity" sentinel (>= 1e12, or a
 *     literal non-finite value) renders "∞" in TOP-TIER GREEN — never RED — and
 *     sorts to the top (the sentinel is a large number, so numeric sort ranks it high).
 * B2: SCREENING rows render their metric cells in a MUTED (grey) style, not
 *     full-saturation semantic color, while keeping the value readable + the badge.
 * B3: a row whose metrics carry liquidated=true shows a distinct LIQUIDATED badge.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import ResultsTable from './ResultsTable'
import { validateWithFreshReplay } from '../../utils/freshReplayValidation'

vi.mock('../../utils/freshReplayValidation', () => ({
  validateWithFreshReplay: vi.fn(),
  failedReplayFilters: () => [],
}))

vi.mock('../../hooks/useGenerator', () => ({
  useGeneratorStore: vi.fn(),
}))

import { useGeneratorStore } from '../../hooks/useGenerator'

// jsdom normalizes style.color to rgb() — compare against the rgb form of the hex tokens
// the component uses (#4ade80 / #f87171 / #9ca3af).
const GREEN = 'rgb(74, 222, 128)'
const RED = 'rgb(248, 113, 113)'
const GREY = 'rgb(167, 179, 208)'

function _row(overrides = {}) {
  return {
    id: 1,
    strategy_name: 'strat_a',
    direction: 'LONG',
    profit_factor: 1.5,
    win_rate: 52,
    max_drawdown_pct: -9,
    total_trades: 40,
    ret_dd_ratio: 1.2,
    stagnation_pct: 20,
    fitness_score: 0.7,
    passes_filters: 1,
    result_class: 'VALIDATED',
    ...overrides,
  }
}

function _store(results) {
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
    loadRun: vi.fn(),
  }
}

beforeEach(() => {
  useGeneratorStore.mockReset()
})

it('exposes keyboard-operable sort controls, state and a bounded table scroller', () => {
  const store = _store([_row()])
  useGeneratorStore.mockReturnValue(store)
  const { container } = render(<ResultsTable />)
  const button = screen.getByRole('button', { name: 'PF aprox.' })
  expect(button.closest('th')).toHaveAttribute('aria-sort', 'none')
  expect(screen.getByRole('button', { name: /FITNESS/ }).closest('th')).toHaveAttribute('aria-sort', 'descending')
  button.focus()
  expect(button).toHaveFocus()
  fireEvent.click(button)
  expect(store.setSort).toHaveBeenCalledWith('profit_factor')
  expect(screen.getByText(/aprox\. \(Cribado\)/)).toBeVisible()
  expect(screen.getByRole('button', { name: 'WR% aprox.' })).toBeVisible()
  expect(container.querySelector('.gen-strategy-scroll')).toHaveStyle({ overflowX: 'auto' })
  expect(container.querySelector('.gen-strategy-table')).toBeInTheDocument()
  expect(container.querySelector('th.gen-strategy-pin-id')).toHaveTextContent('NOMBRE')
  expect(container.querySelector('th.gen-strategy-pin-action')).toHaveTextContent('ACCIONES')
  expect(container.querySelector('td.gen-strategy-pin-action')).toContainElement(screen.getByRole('button', { name: /Ver detalle de strat_a/ }))
})

it('keeps a completed batch launch distinct from filter approval', async () => {
  vi.mocked(validateWithFreshReplay).mockResolvedValue({
    freshRunId: 'fresh-1',
    replayApproval: { verdict: 'REJECTED', checks: [] },
  })
  vi.spyOn(window, 'alert').mockImplementation(() => {})
  useGeneratorStore.mockReturnValue(_store([_row({ result_class: 'SCREENING', strategy_name: 'alpha' })]))
  render(<ResultsTable />)
  fireEvent.click(screen.getByRole('button', { name: 'Validar finalistas' }))
  await waitFor(() => expect(window.alert).toHaveBeenCalled())
  const summary = String(window.alert.mock.calls.at(-1)[0])
  expect(summary).toMatch(/1\/1 completados/)
  expect(summary).toMatch(/Lanzadas y completadas: 1/)
  expect(summary).toMatch(/Aprobadas por filtros: 0/)
  expect(summary).toMatch(/Rechazadas por filtros: 1/)
  expect(summary).toMatch(/no es aprobación/)
  expect(summary).not.toMatch(/validadas/)
  expect(summary).not.toMatch(/1 aprobada/)
})

describe('FIX B1 — infinite profit_factor renders ∞ green', () => {
  it('renders the API sentinel PF as ∞ in top-tier green, not red', () => {
    useGeneratorStore.mockReturnValue(_store([_row({ profit_factor: 1e12 })]))
    render(<ResultsTable />)

    const cell = screen.getByText('∞')
    expect(cell).toBeInTheDocument()
    expect(cell.style.color).toBe(GREEN)
    expect(cell.style.color).not.toBe(RED)
  })

  it('renders a literal non-finite PF as ∞ green too', () => {
    useGeneratorStore.mockReturnValue(_store([_row({ profit_factor: Infinity })]))
    render(<ResultsTable />)

    const cell = screen.getByText('∞')
    expect(cell.style.color).toBe(GREEN)
  })
})

describe('FIX B2 — SCREENING metric cells are muted', () => {
  it('greys the PF cell for a SCREENING row while keeping it readable', () => {
    useGeneratorStore.mockReturnValue(
      _store([_row({ result_class: 'SCREENING', profit_factor: 1.8 })]),
    )
    render(<ResultsTable />)

    // 1.8 would be full-saturation green on a VALIDATED row; SCREENING mutes it.
    const cell = screen.getByText('1,80')
    expect(cell.style.color).toBe(GREY)
    expect(cell.style.color).not.toBe(GREEN)
  })
})

describe('FIX B3 — liquidated flag shows a badge', () => {
  it('shows a LIQUIDATED badge when fitness_json.liquidated is true', () => {
    useGeneratorStore.mockReturnValue(
      _store([_row({ fitness_json: JSON.stringify({ liquidated: true }) })]),
    )
    render(<ResultsTable />)

    expect(screen.getByText(/LIQUIDATED/)).toBeInTheDocument()
  })

  it('does NOT show the badge on a normal row', () => {
    useGeneratorStore.mockReturnValue(_store([_row()]))
    render(<ResultsTable />)

    expect(screen.queryByText(/LIQUIDATED/)).not.toBeInTheDocument()
  })
})
