/**
 * NautilusScreening tests — SDD WU 3.6 Phase 4.
 *
 * Covers:
 * - SCREENING badge renders when result_class === "SCREENING"
 * - SCREENING badge absent when result_class is "LEGACY" or absent
 *
 * Strategy: mock useGeneratorStore, render ResultsTable, assert against DOM.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import ResultsTable from './ResultsTable'

// Module mock — Vitest hoists this above imports.
vi.mock('../../hooks/useGenerator', () => ({
  useGeneratorStore: vi.fn(),
}))

// ── Helpers ───────────────────────────────────────────────────────────────────

function _baseRow(overrides = {}) {
  return {
    id: 1,
    strategy_name: 'test_strategy',
    direction: 'LONG',
    profit_factor: 1.8,
    win_rate: 55,
    max_drawdown_pct: -8,
    total_trades: 42,
    ret_dd_ratio: 1.5,
    stagnation_pct: 18,
    fitness_score: 0.75,
    passes_filters: 1,
    result_class: 'LEGACY',
    ...overrides,
  }
}

function _storeWith(results) {
  return {
    results,
    allResults: [],
    status: 'completed',
    loading: false,
    sortKey: 'fitness_score',
    sortDir: 'desc',
    expandedId: null,
    showAllResults: false,
    runType: 'auto',
    setSort: vi.fn(),
    setExpanded: vi.fn(),
    setShowAllResults: vi.fn(),
    saveStrategy: vi.fn(),
    downloadYaml: vi.fn(),
  }
}

// ── Tests ─────────────────────────────────────────────────────────────────────

describe('SCREENING badge (ResultsTable)', () => {
  beforeEach(async () => {
    vi.clearAllMocks()
    const mod = await import('../../hooks/useGenerator')
    mod.useGeneratorStore.mockReturnValue(_storeWith([]))
  })

  it('renders SCREENING badge when result_class === "SCREENING"', async () => {
    const mod = await import('../../hooks/useGenerator')
    mod.useGeneratorStore.mockReturnValue(
      _storeWith([_baseRow({ result_class: 'SCREENING', strategy_name: 'nautilus_strat' })])
    )
    render(<ResultsTable />)
    expect(screen.getByText('SCREENING')).toBeInTheDocument()
  })

  it('does NOT render SCREENING badge when result_class === "LEGACY"', async () => {
    const mod = await import('../../hooks/useGenerator')
    mod.useGeneratorStore.mockReturnValue(
      _storeWith([_baseRow({ result_class: 'LEGACY', strategy_name: 'legacy_strat' })])
    )
    render(<ResultsTable />)
    expect(screen.queryByText('SCREENING')).not.toBeInTheDocument()
  })

  it('does NOT render SCREENING badge when result_class is absent', async () => {
    const mod = await import('../../hooks/useGenerator')
    const row = _baseRow({ strategy_name: 'no_class_strat' })
    delete row.result_class
    mod.useGeneratorStore.mockReturnValue(_storeWith([row]))
    render(<ResultsTable />)
    expect(screen.queryByText('SCREENING')).not.toBeInTheDocument()
  })
})
