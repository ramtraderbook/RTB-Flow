/**
 * ResultsPanel tests — the trust-aware read-out of a completed backtest.
 *
 * The load-bearing behaviour: a SCREENING result must visibly refuse to be read
 * as PnL and must offer a one-click promotion; a VALIDATED result must not.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import ResultsPanel from './ResultsPanel'
import analysisSource from '../AIAnalysisPanel.tsx?raw'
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

describe('ResultsPanel — ejecución maker', () => {
  it('shows the reported rule separately from the request', () => {
    const result = makeResult('VALIDATED')
    result.requested_limit_fill_rule = 'touch'
    result.metrics!.limit_fill_rule = 'cross'
    result.metrics!.limit_entry = { submitted: 1234 }
    render(<ResultsPanel result={result} onPromote={vi.fn()} />)
    expect(screen.getByRole('region', { name: 'Ejecución maker' })).toBeInTheDocument()
    expect(screen.getByText('Cruce (conservadora)')).toBeInTheDocument()
    expect(screen.getByText('Toque (optimista)')).toBeInTheDocument()
    expect(screen.getByText('1.234')).toBeInTheDocument()
  })

  it('does not show maker metrics or an effective rule on MARKET-only results', () => {
    const result = makeResult('VALIDATED')
    result.requested_limit_fill_rule = 'touch'
    render(<ResultsPanel result={result} onPromote={vi.fn()} />)
    expect(screen.queryByRole('region', { name: 'Ejecución maker' })).not.toBeInTheDocument()
    expect(screen.queryByText('Regla aplicada')).not.toBeInTheDocument()
    expect(screen.getByText(/Toque \(optimista\).*no aplicada/)).toBeInTheDocument()
  })
})

describe('ResultsPanel — SCREENING', () => {
  it.each([{ entry_signal_count: 0, entry_times: [100], count: 0 }, { entry_times: [100, 200], count: 2 }])(
    'shows only maker screening signals ($count), not execution metrics',
    ({ count, ...signalEvidence }) => {
      const result = makeResult('SCREENING')
      result.metrics = {
        result_class: 'SCREENING', execution_ignored: 'maker',
        execution_note: 'Maker execution ignored for screening; maker PnL requires a fresh Replay Nautilus.',
        ...signalEvidence,
      }
      render(<ResultsPanel result={result} onPromote={vi.fn()} />)
      expect(screen.getByText('Ejecución maker ignorada')).toBeInTheDocument()
      expect(screen.getByText(result.metrics.execution_note as string)).toBeInTheDocument()
      expect(screen.getByText(`${count} señales de entrada`)).toBeInTheDocument()
      expect(screen.queryByText('PnL neto')).not.toBeInTheDocument()
      expect(screen.getByRole('button', { name: 'Aplicar preset Validación' })).toBeInTheDocument()
    },
  )

  it('uses the informational data colour for compat execution', () => {
    render(<ResultsPanel result={makeResult('SCREENING')} onPromote={vi.fn()} />)
    expect(screen.getByText('compat_fixed_slippage').style.color).toBe('var(--color-info)')
  })

  it('renders suppressed tiles with neutral text and no reduced opacity', () => {
    render(<ResultsPanel result={makeResult('SCREENING')} onPromote={vi.fn()} />)
    const tile = screen.getByText('PnL neto').parentElement as HTMLElement
    expect(tile.children[1]).toHaveTextContent('+123,45 USDT')
    expect((tile.children[1] as HTMLElement).style.color).toBe('var(--color-neutral)')
    expect((tile.children[1] as HTMLElement).style.opacity).toBe('')
    expect(tile.style.opacity === '' || Number(tile.style.opacity) >= 1).toBe(true)
    expect(screen.getAllByText('no significativo').length).toBeGreaterThan(0)
  })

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

    // Suppressed cells remain distinguishable without dimming their text or marker.
    for (const marker of markers) {
      const cell = marker.closest('td') as HTMLTableCellElement
      expect(cell.style.color).toBe('var(--color-neutral)')
      expect(cell.style.opacity === '' || Number(cell.style.opacity) >= 1).toBe(true)
    }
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


describe('ResultsPanel — L2 experimental audit', () => {
  it('renders a bounded audit, marks omitted facts unavailable, and offers no promotion CTA', () => {
    const result = makeResult('EXPERIMENTAL')
    result.execution_mode = 'nautilus_l2_fill'
    result.metrics = {
      ...result.metrics,
      l2_experimental_audit: {
        execution_mode: 'nautilus_l2_fill',
        result_class: 'EXPERIMENTAL',
        scope: 'backtest_only',
        purpose: 'sensitivity_only',
        promotion_allowed: false,
        evidence_class: 'fixture',
        fixture_vs_production: 'fixture_bytes_real_native_engine_mechanics',
        manifest_identity: { binding_hash: 'bound-123', authority_hash: 'authority-456' },
        raw_l2_hashes: { checkpoint: ['checkpoint-hash'], diff: ['diff-hash'] },
        auxiliary_hashes: { agg_trade: ['aux-hash'] },
        clean_eligible_segments: [{ segment_id: 'clean-1', duration_ms: 600_000 }],
        excluded_segments: [{ segment_id: 'short-2', duration_ms: 20_000, reason: 'below_warmup' }],
        gap_clear_reseed: { gaps: 1, reseeds: 1 },
        genuine_native_fills: [{ price: 101, quantity: 1 }],
        fully_contained_trades: [{ trade_id: 'contained-1' }],
        censorship: { orders: 2, positions: 1 },
        gate_evidence: { admission: 'passed' },
        fixed_order_macro_decision_audit: [{ decision: 'BYPASSED' }],
        streaming: { cycles: 2 },
        queue_warning: 'conservative queue approximation; not exchange FIFO truth',
        exchange_fifo_claim: 'not_claimed',
        bucket_archive_disclaimer: 'The 1 Hz $100 bucket archive is not fill input.',
      },
    }

    render(<ResultsPanel result={result} onPromote={vi.fn()} />)

    expect(screen.getByText('AUDITORÍA L2 EXPERIMENTAL')).toBeInTheDocument()
    expect(screen.getByText(/L2 EXPERIMENTAL — Sólo backtest de sensibilidad/)).toBeInTheDocument()
    expect(screen.getByText(/Identidad de configuración/)).toBeInTheDocument()
    expect(screen.getByText(/Identidad de ejecución/)).toBeInTheDocument()
    expect(screen.getByText(/Órdenes \/ posiciones censuradas/)).toBeInTheDocument()
    expect(screen.getByText(/fixture_bytes_real_native_engine_mechanics/)).toBeInTheDocument()
    expect(screen.getByText(/contained-1/)).toBeInTheDocument()
    expect(screen.getByText(/conservative queue approximation; not exchange FIFO truth/)).toBeInTheDocument()
    expect(screen.getAllByText('No disponible / no medido')).not.toHaveLength(0)
    expect(screen.getByText(/no es evidencia de mercado capturado ni FIFO de exchange/)).toBeInTheDocument()
    expect(screen.queryByText('Aplicar preset Validación')).toBeNull()
  })
})

// The analysis evidence footer must not expose file-reader output as JSX copy.
it('keeps the analysis evidence footer free of tool-output artifacts', () => {
  const footer = analysisSource.match(/<p[^>]*>[^<]*\{total\} indicadores enviados[\s\S]*?<\/p>/)?.[0]
  expect(footer).toBeDefined()
  expect(footer).toContain('GET /api/analysis/snapshot')
  expect(footer).not.toContain('more lines in file')
})
