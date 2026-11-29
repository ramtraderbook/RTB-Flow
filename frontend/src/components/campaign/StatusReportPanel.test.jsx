import { describe, it, expect } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import StatusReportPanel from './StatusReportPanel'

function stage(overrides = {}) {
  return {
    gate_id: 'cribado',
    present: true,
    verdict: 'PASS',
    gate_result_id: 5,
    artifact_path: null,
    artifact_sha256: 'a'.repeat(64),
    produced_at_ms: 1735689600000,
    linked_to_transition: true,
    details: { result_class: 'SCREENING', signals_present: true },
    integrity_checked: true,
    ...overrides,
  }
}

function report(overrides = {}) {
  return {
    campaign_id: 'camp-1',
    candidate_id: 'cand-1',
    current_state: 'CRIBADO_PASSED',
    stages: [stage()],
    ...overrides,
  }
}

describe('StatusReportPanel', () => {
  it('shows opaque artifact and companion hashes without paths', () => {
    const hash = 'a'.repeat(64), companion = 'b'.repeat(64)
    const s = stage({ artifact_path: null, artifact_sha256: hash,
      details: { companion_artifacts: { equity: { available: true, sha256: companion } } } })
    render(<StatusReportPanel state={{ data: report({ stages: [s] }), loading: false, error: null }} />)
    const card = within(screen.getByTestId('stage-cribado'))
    expect(card.getByTitle(hash)).toHaveTextContent('sha256 aaaaaaaaaaaa…')
    expect(card.getByTitle(companion)).toHaveTextContent('disponible · sha256 bbbbbbbbbbbb…')
    expect(card.queryByText(/results\/x/)).not.toBeInTheDocument()
  })
  it('shows verified optimization details in European format', () => {
    const details = { verdict: 'PASS', winner: { point_id: 'p0002', objective: 1234.56 },
      shortlist: ['p0001', 'p0002'], discarded_by_prefilter: 1234, not_shortlisted: 5678, dispatch_count: 1236,
      base_config_id: 'base', promoted_config_id: 'winner' }
    render(<StatusReportPanel state={{ data: report({ stages: [stage({ gate_id: 'optimization', details })] }), loading: false, error: null }} />)
    const card = within(screen.getByTestId('stage-optimization'))
    expect(card.getByText('Optimización')).toBeInTheDocument()
    expect(card.getByText(/Ganador: p0002 · Objetivo: 1\.234,56/)).toBeInTheDocument()
    expect(card.getByText(/Lista corta: p0001, p0002/)).toBeInTheDocument()
    expect(card.getByText(/Descartados por Cribado: 1\.234 · Fuera de la lista corta: 5\.678 · Ejecuciones: 1\.236/)).toBeInTheDocument()
    expect(card.getByText(/Configuración: base → winner/)).toBeInTheDocument()
  })
  it('shows sensitivity diagnostics and verified stress without inventing OAT', () => {
    const s = stage({ gate_id: 'sensitivity', details: { criteria: {
      dsr: { value: 0.72, bound: 0.6, status: 'PASS' }, pbo: { value: 0.2, status: 'DIAGNOSTIC' },
    }, n_trials: 1234 }, mc_stress: { n_sims: 1234, risk_of_ruin: 0.1,
      drawdown_p50: 1, drawdown_p80: 2, drawdown_p90: 3, drawdown_p95: 4,
      final_profit_p10: -10, final_profit_p50: 1234.56, final_profit_p90: 30 } })
    render(<StatusReportPanel state={{ data: report({ stages: [s] }), loading: false, error: null }} />)
    const card = within(screen.getByTestId('stage-sensitivity'))
    expect(card.getByText(/1\.234,56/)).toBeInTheDocument()
    expect(card.getByText(/Probabilidad de ruina: 10,00%/)).toBeInTheDocument()
    expect(card.getByText(/DSR: 0,72/)).toBeInTheDocument()
    expect(card.getByText('OAT: no declarado en los parámetros aprobados')).toBeInTheDocument()
    expect(card.getByText(/parámetros.*no disponible/i)).toBeInTheDocument()
  })

  it('shows absent stress without inventing values', () => {
    render(<StatusReportPanel state={{ data: report({ stages: [stage({ gate_id: 'sensitivity', present: false })] }), loading: false, error: null }} />)
    expect(screen.getByText(/Monte Carlo.*no disponible/i)).toBeInTheDocument()
    expect(screen.getByText('OAT: pendiente (la sensibilidad todavía no corrió)')).toBeInTheDocument()
  })
  it.each(['ENGINE_ERROR', 'INCONCLUSIVE', null])('shows unverifiable OAT for %s', (verdict) => {
    render(<StatusReportPanel state={{ data: report({ stages: [stage({ gate_id: 'sensitivity', verdict, details: {} })] }), loading: false, error: null }} />)
    expect(screen.getByText('OAT: no verificable (la etapa no terminó)')).toBeInTheDocument()
  })
  it('shows no declaration for completed FAIL', () => {
    render(<StatusReportPanel state={{ data: report({ stages: [stage({ gate_id: 'sensitivity', verdict: 'FAIL', details: {} })] }), loading: false, error: null }} />)
    expect(screen.getByText('OAT: no declarado en los parámetros aprobados')).toBeInTheDocument()
  })
  it('shows declared OAT summary and points in European format', () => {
    const oat = { verdict: 'PASS', threshold: 0.5, n_robust: 1, n_neighbours: 2,
      points: [{ point_id: 'p', parameter: 'required_conditions.0.value', value: 1234.56, trades: 10, pnl: 1234.56, robust: true }] }
    render(<StatusReportPanel state={{ data: report({ stages: [stage({ gate_id: 'sensitivity', details: { oat } })] }), loading: false, error: null }} />)
    const card = within(screen.getByTestId('stage-sensitivity'))
    expect(card.getByText('OAT: PASS · robustos 1/2 (umbral 0,50)')).toBeInTheDocument()
    const table = within(card.getByRole('table', { name: 'OAT' }))
    expect(table.getByText('required_conditions.0.value')).toBeInTheDocument()
    expect(table.getAllByText('1.234,56')).toHaveLength(2)
    expect(table.getByText('sí')).toBeInTheDocument()
  })
  it('shows distribution criterion and measured values', () => {
    const oat = { verdict: 'PASS', criterion: 'distribution-v1', profitable_fraction: 0.8,
      median_pnl: 50, p25_pnl: 20, min_profitable_fraction: 0.8, min_median_retention: 0.5, points: [] }
    render(<StatusReportPanel state={{ data: report({ stages: [stage({ gate_id: 'sensitivity', details: { oat } })] }), loading: false, error: null }} />)
    const card = within(screen.getByTestId('stage-sensitivity'))
    expect(card.getByText('Criterio: distribution-v1')).toBeInTheDocument()
    expect(card.getByText(/Fracción rentable: 80,00% · Mediana PnL: 50,00 · P25 PnL: 20,00/)).toBeInTheDocument()
  })
  it('shows declared OAT skipped because DSR did not pass', () => {
    const oat = { status: 'skipped', reason: 'dsr_failed' }
    render(<StatusReportPanel state={{ data: report({ stages: [stage({ gate_id: 'sensitivity', details: { oat } })] }), loading: false, error: null }} />)
    const card = within(screen.getByTestId('stage-sensitivity'))
    expect(card.getByText('OAT: omitido (DSR no pasó)')).toBeInTheDocument()
    expect(card.queryByRole('table', { name: 'OAT' })).toBeNull()
  })
  it('renders a loading state', () => {
    render(<StatusReportPanel state={{ data: null, loading: true, error: null }} />)
    expect(screen.getByText(/Cargando reporte/)).toBeInTheDocument()
  })

  it('renders a 409 ReportIntegrityError banner distinctly — the whole report refused to render', () => {
    render(
      <StatusReportPanel
        state={{ data: null, loading: false, error: { status: 409, detail: 'verdict mismatch' } }}
      />,
    )
    expect(screen.getByText(/ReportIntegrityError/)).toBeInTheDocument()
    expect(screen.getByText(/verdict mismatch/)).toBeInTheDocument()
  })

  it('renders current_state verbatim', () => {
    render(<StatusReportPanel state={{ data: report(), loading: false, error: null }} />)
    expect(screen.getByText('CRIBADO_PASSED')).toBeInTheDocument()
  })

  it('HARD RULE: integrity_checked=true renders a prominent RE-VERIFICADO badge, not a tooltip', () => {
    render(
      <StatusReportPanel
        state={{ data: report({ stages: [stage({ integrity_checked: true })] }), loading: false, error: null }}
      />,
    )
    const badge = screen.getByTestId('integrity-badge-cribado')
    expect(badge).toHaveTextContent('RE-VERIFICADO')
    // The explanation is inline text in the DOM, not a title/hover-only attribute.
    expect(screen.getByText(/RE-DERIVADO desde el agregado per-item/)).toBeInTheDocument()
  })

  it('HARD RULE: integrity_checked=false renders a distinct SIN RE-VERIFICAR badge with its reason inline', () => {
    render(
      <StatusReportPanel
        state={{
          data: report({
            stages: [stage({ gate_id: 'smoke', verdict: 'PASS', integrity_checked: false })],
          }),
          loading: false,
          error: null,
        }}
      />,
    )
    const badge = screen.getByTestId('integrity-badge-smoke')
    expect(badge).toHaveTextContent('SIN RE-VERIFICAR')
    expect(screen.getByText(/no es re-derivable de forma estructuralmente probada/)).toBeInTheDocument()
  })

  it('ENGINE_ERROR rows are never recomputed — explanation says so, badge stays SIN RE-VERIFICAR', () => {
    render(
      <StatusReportPanel
        state={{
          data: report({
            stages: [stage({ gate_id: 'replay', verdict: 'ENGINE_ERROR', integrity_checked: false })],
          }),
          loading: false,
          error: null,
        }}
      />,
    )
    expect(screen.getByTestId('integrity-badge-replay')).toHaveTextContent('SIN RE-VERIFICAR')
    expect(screen.getByText(/error de motor/)).toBeInTheDocument()
  })

  it('an absent stage renders AUSENTE, never a fabricated verdict or integrity badge', () => {
    render(
      <StatusReportPanel
        state={{
          data: report({
            stages: [
              stage({
                gate_id: 'oos',
                present: false,
                verdict: null,
                gate_result_id: null,
                artifact_path: null,
                artifact_sha256: null,
                produced_at_ms: null,
                linked_to_transition: false,
                details: null,
                integrity_checked: false,
              }),
            ],
          }),
          loading: false,
          error: null,
        }}
      />,
    )
    const card = screen.getByTestId('stage-oos')
    expect(within(card).getByText('AUSENTE')).toBeInTheDocument()
    expect(within(card).queryByTestId('integrity-badge-oos')).not.toBeInTheDocument()
  })

  it('Judgment Day finding E: present=true with verdict=null does not crash — renders INCONCLUSIVE chrome, no TypeError', () => {
    render(
      <StatusReportPanel
        state={{
          data: report({ stages: [stage({ gate_id: 'smoke', present: true, verdict: null })] }),
          loading: false,
          error: null,
        }}
      />,
    )
    const card = screen.getByTestId('stage-smoke')
    expect(within(card).getByTestId('integrity-badge-smoke')).toBeInTheDocument()
  })

  it('Judgment Day finding H: an absent stage under a TERMINAL candidate state (CANDIDATE_REJECTED) reads as unreachable, not AUSENTE', () => {
    render(
      <StatusReportPanel
        state={{
          data: report({
            current_state: 'CANDIDATE_REJECTED',
            stages: [
              stage({
                gate_id: 'oos',
                present: false,
                verdict: null,
                integrity_checked: false,
                details: null,
              }),
            ],
          }),
          loading: false,
          error: null,
        }}
      />,
    )
    const card = screen.getByTestId('stage-oos')
    expect(within(card).getByTestId('unreachable-badge-oos')).toHaveTextContent('INALCANZABLE')
    expect(within(card).queryByText('AUSENTE')).not.toBeInTheDocument()
  })

  it('Judgment Day finding H: an absent stage under a NON-terminal candidate state still reads as AUSENTE, not unreachable', () => {
    render(
      <StatusReportPanel
        state={{
          data: report({
            current_state: 'CRIBADO_PASSED',
            stages: [
              stage({
                gate_id: 'oos',
                present: false,
                verdict: null,
                integrity_checked: false,
                details: null,
              }),
            ],
          }),
          loading: false,
          error: null,
        }}
      />,
    )
    const card = screen.getByTestId('stage-oos')
    expect(within(card).getByText('AUSENTE')).toBeInTheDocument()
    expect(within(card).queryByTestId('unreachable-badge-oos')).not.toBeInTheDocument()
  })

  it('Judgment Day round 2 finding D: an absent stage under APPROVED_FOR_REAL reads as missing evidence, not merely unreachable', () => {
    render(
      <StatusReportPanel
        state={{
          data: report({
            current_state: 'APPROVED_FOR_REAL',
            stages: [
              stage({
                gate_id: 'oos',
                present: false,
                verdict: null,
                integrity_checked: false,
                details: null,
              }),
            ],
          }),
          loading: false,
          error: null,
        }}
      />,
    )
    const card = screen.getByTestId('stage-oos')
    expect(within(card).getByTestId('missing-evidence-badge-oos')).toHaveTextContent('EVIDENCIA FALTANTE')
    expect(within(card).queryByTestId('unreachable-badge-oos')).not.toBeInTheDocument()
    expect(within(card).queryByText('AUSENTE')).not.toBeInTheDocument()
  })

  it('Judgment Day round 2 finding B: redacts a reserved oos_from/oos_to key smuggled inside stage.artifact_path', () => {
    render(
      <StatusReportPanel
        state={{
          data: report({
            stages: [
              stage({
                gate_id: 'cribado',
                artifact_path: '{"path": "results/x.json", "oos_from": "2026-07-01"}',
              }),
            ],
          }),
          loading: false,
          error: null,
        }}
      />,
    )
    expect(screen.queryByText(/2026-07-01/)).not.toBeInTheDocument()
  })

  it('renders the gate details as key:value pairs, redacting a smuggled oos_from/oos_to key (defense-in-depth)', () => {
    render(
      <StatusReportPanel
        state={{
          data: report({
            stages: [
              stage({
                gate_id: 'approved_for_paper',
                details: { scenarios: { verdict: 'PASS' }, oos_from: '2026-07-01', oos_to: '2026-07-08' },
              }),
            ],
          }),
          loading: false,
          error: null,
        }}
      />,
    )
    expect(screen.queryByText(/2026-07-01/)).not.toBeInTheDocument()
    expect(screen.queryByText(/2026-07-08/)).not.toBeInTheDocument()
    expect(screen.getByText(/clave reservada de la ventana OOS/)).toBeInTheDocument()
  })
})
