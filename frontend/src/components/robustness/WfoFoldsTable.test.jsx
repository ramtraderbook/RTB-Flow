import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import WfoFoldsTable from './WfoFoldsTable'

function fold(overrides = {}) {
  return {
    fold_id: 1,
    is_metrics: {
      total_pnl_pct: 5.2,
      total_pnl: 520,
      total_trades: 40,
      win_rate: 55.0,
      sharpe_ratio: 1.4,
      execution_mode: 'nautilus_trade_fill',
      validation_status: 'VALIDATED',
      source_dir: 'results/x',
      profit_factor: 1.8,
      calmar_ratio: 2.1,
      max_drawdown_pct: -8.5,
      exit_model: 'native_bracket',
    },
    oos_metrics: {
      total_pnl_pct: 3.1,
      total_pnl: 310,
      total_trades: 12,
      win_rate: 50.0,
      sharpe_ratio: 0.9,
      execution_mode: 'nautilus_trade_fill',
      validation_status: 'VALIDATED',
      source_dir: 'results/y',
      profit_factor: 1.3,
      calmar_ratio: 1.1,
      max_drawdown_pct: -5.2,
      exit_model: 'native_bracket',
    },
    decay_pct: -0.404,
    is_window: ['2026-01-01', '2026-02-01'],
    oos_window: ['2026-02-02', '2026-02-16'],
    gap_days: 1,
    params: { threshold: 0.5 },
    candidate_params: [{ threshold: 0.5 }, { threshold: 0.6 }],
    n_completed_trials: 20,
    overfit_stats: { dsr: 0.65 },
    seed: 42,
    decay_scoreable: true,
    ...overrides,
  }
}

function report(overrides = {}) {
  return {
    schema_version: 'familia_b_wfo/4',
    generated_at: '2026-07-08T00:00:00Z',
    run: {},
    decay_metric: 'total_pnl_pct',
    fitness_metric: 'sharpe_ratio',
    folds: [fold()],
    oos_profitable_count: 1,
    median_decay_pct: -0.404,
    verdict: 'WARNING',
    dsr: 0.65,
    dsr_incomplete: false,
    decay_incomplete: false,
    ...overrides,
  }
}

describe('WfoFoldsTable', () => {
  it('renders the report-level verdict verbatim (does not recompute it)', () => {
    render(<WfoFoldsTable report={report({ verdict: 'FAIL' })} />)
    expect(screen.getByText('FAIL')).toBeInTheDocument()
  })

  it('renders median_decay_pct and oos_profitable_count summary', () => {
    render(<WfoFoldsTable report={report()} />)
    expect(screen.getAllByText(/-40,40%/).length).toBeGreaterThan(0)
    expect(screen.getByText(/OOS profitable:/).parentElement.textContent).toMatch('1')
  })

  it('renders median_decay_pct/decay_pct as FRACTION-scale x100 (CRITICAL 100x unit fix)', () => {
    render(
      <WfoFoldsTable
        report={report({ median_decay_pct: -0.55, folds: [fold({ decay_pct: -0.55 })] })}
      />
    )
    expect(screen.getAllByText('-55,00%').length).toBeGreaterThan(0)
  })

  it('renders one row per fold, multi-fold', () => {
    render(
      <WfoFoldsTable
        report={report({
          folds: [fold({ fold_id: 1 }), fold({ fold_id: 2 })],
        })}
      />
    )
    const rows = screen.getAllByRole('row')
    // header row + 2 data rows
    expect(rows).toHaveLength(3)
  })

  it('null metrics render "—", never the literal null/undefined', () => {
    const { container } = render(
      <WfoFoldsTable
        report={report({
          folds: [
            fold({
              is_metrics: { total_pnl_pct: null, sharpe_ratio: null, win_rate: null, max_drawdown_pct: null },
              oos_metrics: { total_pnl_pct: null, sharpe_ratio: null, win_rate: null, max_drawdown_pct: null },
              decay_pct: null,
              overfit_stats: null,
            }),
          ],
          dsr: null,
        })}
      />
    )
    expect(container.textContent).not.toMatch(/null|undefined/i)
    expect(screen.getAllByText('—').length).toBeGreaterThan(0)
  })

  it('missing report renders empty-state, no crash', () => {
    render(<WfoFoldsTable report={null} />)
    expect(screen.getByText(/No WFO report available/)).toBeInTheDocument()
  })

  it('empty folds array renders "No folds" without crashing', () => {
    render(<WfoFoldsTable report={report({ folds: [] })} />)
    expect(screen.getByText(/No folds in this report/)).toBeInTheDocument()
  })

  it('dsr_incomplete/decay_incomplete surfaces a downgrade note', () => {
    render(<WfoFoldsTable report={report({ dsr_incomplete: true })} />)
    expect(screen.getByText(/DSR is incomplete/)).toBeInTheDocument()
  })

  it('unknown verdict falls back to INCONCLUSIVE styling, still renders its own text', () => {
    render(<WfoFoldsTable report={report({ verdict: undefined })} />)
    expect(screen.getByText('INCONCLUSIVE')).toBeInTheDocument()
  })
})
