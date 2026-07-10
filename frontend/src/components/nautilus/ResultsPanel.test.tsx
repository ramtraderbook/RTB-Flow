/**
 * ResultsPanel tests — the trust-aware read-out of a completed backtest.
 *
 * The load-bearing behaviour: a SCREENING result must visibly refuse to be read
 * as PnL and must offer a one-click promotion; a VALIDATED result must not.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import ResultsPanel from './ResultsPanel'
import type { RunResult } from './nautilusApi'
import type { ResultClass } from './nautilusDoctrine'

function makeResult(resultClass: ResultClass): RunResult {
  return {
    run_id: 'r1',
    strategy: 'momentum_long',
    execution_mode: resultClass === 'SCREENING' ? 'compat_fixed_slippage' : 'nautilus_trade_fill',
    result_class: resultClass,
    trades: [],
    metrics: {
      initial_capital: 500,
      total_pnl: 123.45,
      total_pnl_pct: 24.69,
      win_rate: 55,
      profit_factor: 1.8,
      total_trades: 40,
      result_class: resultClass,
      by_exit_reason: {
        take_profit_1: { count: 3, win_rate: 100, total_pnl: 60, avg_pnl: 20 },
        stop_loss: { count: 2, win_rate: 0, total_pnl: -30, avg_pnl: -15 },
      },
      by_market_mode: {
        TRENDING_BULLISH: { trades: 3, win_rate: 100, total_pnl: 60, avg_pnl: 20 },
        RANGING: { trades: 2, win_rate: 0, total_pnl: -30, avg_pnl: -15 },
      },
    },
  }
}

describe('ResultsPanel — SCREENING', () => {
  it('suppresses the PnL tiles and shows the promote CTA', () => {
    const onPromote = vi.fn()
    render(<ResultsPanel result={makeResult('SCREENING')} onPromote={onPromote} />)

    // The promote call-to-action is present.
    expect(
      screen.getByText(/Volvé a correr con el preset Validación para averiguarlo\./),
    ).toBeInTheDocument()
    // PnL tiles are marked as not meaningful (degraded suppression).
    expect(screen.getAllByText('no significativo').length).toBeGreaterThan(0)

    // The CTA button fires onPromote.
    fireEvent.click(screen.getByText('Aplicar preset Validación'))
    expect(onPromote).toHaveBeenCalledTimes(1)
  })
})

describe('ResultsPanel — VALIDATED', () => {
  it('does not suppress PnL and offers no promote CTA', () => {
    const onPromote = vi.fn()
    render(<ResultsPanel result={makeResult('VALIDATED')} onPromote={onPromote} />)

    expect(screen.queryByText(/Volvé a correr con el preset Validación/)).toBeNull()
    expect(screen.queryByText('no significativo')).toBeNull()
    // The trustworthy headline explains this is promotable.
    expect(screen.getByText('Confiable para promover')).toBeInTheDocument()
  })
})

// FIX-2: the BY EXIT REASON / BY MARKET MODE tables must NOT render Cribado PnL as
// profitable-and-real. Their PnL and win-rate cells suppress when SCREENING.
describe('ResultsPanel — SCREENING breakdown suppression', () => {
  it('marks breakdown PnL/win cells as not meaningful and neutral (not colored)', () => {
    render(<ResultsPanel result={makeResult('SCREENING')} onPromote={vi.fn()} />)

    // Every suppressed breakdown cell carries the n/m marker (title="not meaningful").
    const markers = screen.getAllByTitle('no significativo')
    // 2 tables × 2 rows × (win% + total + avg) = 12 suppressed cells.
    expect(markers.length).toBe(12)

    // A positive breakdown PnL (60) must not be colored positive/negative — its cell
    // is neutral. Grab the cell holding the +60 value and assert its color token.
    const cell = screen.getAllByText('n/m')[0].closest('td') as HTMLTableCellElement
    expect(cell.style.color).toContain('neutral')
  })

  it('a VALIDATED breakdown keeps colored, non-suppressed cells', () => {
    render(<ResultsPanel result={makeResult('VALIDATED')} onPromote={vi.fn()} />)
    expect(screen.queryAllByTitle('no significativo')).toHaveLength(0)
  })
})

// FIX-2 / B-003: the CSV export must tag SCREENING data and prefix its filename.
describe('ResultsPanel — CSV export tagging', () => {
  let mockAnchor: { href: string; download: string; click: ReturnType<typeof vi.fn> }

  beforeEach(() => {
    mockAnchor = { href: '', download: '', click: vi.fn() }
    globalThis.URL.createObjectURL = vi.fn(() => 'blob:mock')
    globalThis.URL.revokeObjectURL = vi.fn()
    // Only intercept the download anchor — React's own createElement calls during
    // render must return real nodes, or appendChild throws.
    const realCreate = document.createElement.bind(document)
    vi.spyOn(document, 'createElement').mockImplementation((tag: string) =>
      tag === 'a' ? (mockAnchor as unknown as HTMLElement) : realCreate(tag),
    )
  })
  afterEach(() => vi.restoreAllMocks())

  it('prefixes the SCREENING trades CSV filename', () => {
    render(<ResultsPanel result={makeResult('SCREENING')} onPromote={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'CSV de trades' }))
    expect(mockAnchor.download).toBe('SCREENING_momentum_long_trades.csv')
  })

  it('does not prefix a VALIDATED trades CSV filename', () => {
    render(<ResultsPanel result={makeResult('VALIDATED')} onPromote={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: 'CSV de trades' }))
    expect(mockAnchor.download).toBe('momentum_long_trades.csv')
  })
})
