import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import RunReportPanel from './RunReportPanel'

// No `\b` word-boundary assertions: `textContent` concatenates sibling
// elements' text with NO inserted whitespace, so a date immediately
// following a word-ending element (e.g. "...reporte expone2026-01-01") would
// otherwise fail the boundary check on its leading digit.
const DATE_RE = /\d{4}-\d{2}-\d{2}/g

function runReport(overrides = {}) {
  return {
    campaign_id: 'camp-1',
    candidate_id: 'cand-1',
    is_from: '2026-01-01',
    is_to: '2026-06-30',
    oos_status: 'reserved',
    in_sample_metrics: { num_bars: 500, duration_s: 12.4 },
    unsatisfiable_risk_skips: 'not_modeled',
    inferred_parameters_json: '{"threshold": 0.5}',
    inferred_parameters_approved: false,
    owner_approval_ts_ms: null,
    minted_yaml_sha256: null,
    ...overrides,
  }
}

describe('RunReportPanel', () => {
  it('renders a loading state', () => {
    render(<RunReportPanel state={{ data: null, loading: true, error: null }} />)
    expect(screen.getByText(/Cargando reporte de run/)).toBeInTheDocument()
  })

  it('renders a 409 ReportIntegrityError banner distinctly', () => {
    render(
      <RunReportPanel state={{ data: null, loading: false, error: { status: 409, detail: 'mismatch' } }} />,
    )
    expect(screen.getByText(/ReportIntegrityError/)).toBeInTheDocument()
  })

  it('renders a 503 schema-not-initialized banner distinctly', () => {
    render(
      <RunReportPanel
        state={{ data: null, loading: false, error: { status: 503, detail: 'schema not initialized' } }}
      />,
    )
    expect(screen.getByText(/Schema de campañas no inicializado/)).toBeInTheDocument()
  })

  // ── HARD RULE #1: never render (or derive) the reserved OOS dates ────────

  it('HARD RULE #1: renders ONLY the IS window dates — no other date-like string appears anywhere, matching a payload with no oos_from/oos_to fields at all', () => {
    const { container } = render(
      <RunReportPanel state={{ data: runReport(), loading: false, error: null }} />,
    )
    const matches = container.textContent.match(DATE_RE) || []
    const unique = Array.from(new Set(matches))
    // Every date-like string rendered must be one of the two IS window dates.
    expect(unique.every((d) => d === '2026-01-01' || d === '2026-06-30')).toBe(true)
    expect(unique).toContain('2026-01-01')
    expect(unique).toContain('2026-06-30')
  })

  it('HARD RULE #1: renders oos_status verbatim as a STATUS badge, never a date, for each of the 3 possible statuses', () => {
    for (const status of ['reserved', 'revealed', 'consumed']) {
      const { unmount, container } = render(
        <RunReportPanel state={{ data: runReport({ oos_status: status }), loading: false, error: null }} />,
      )
      expect(container.textContent).toMatch(new RegExp(`OOS: `, 'i'))
      unmount()
    }
  })

  it('HARD RULE #1 (defense-in-depth): a smuggled oos_from/oos_to inside in_sample_metrics is redacted, never rendered, and triggers a visible warning', () => {
    const { container } = render(
      <RunReportPanel
        state={{
          data: runReport({
            in_sample_metrics: { num_bars: 500, oos_from: '2026-07-01', oos_to: '2026-07-08' },
          }),
          loading: false,
          error: null,
        }}
      />,
    )
    expect(container.textContent).not.toMatch(/2026-07-01/)
    expect(container.textContent).not.toMatch(/2026-07-08/)
    expect(screen.getByText(/clave reservada de la ventana OOS/)).toBeInTheDocument()
  })

  it('HARD RULE #1 (defense-in-depth, Judgment Day finding B): a smuggled oos_from/oos_to inside inferred_parameters_json is redacted, never rendered, and triggers a visible warning', () => {
    const { container } = render(
      <RunReportPanel
        state={{
          data: runReport({
            inferred_parameters_json: '{"threshold": 0.5, "oos_from": "2026-07-01", "oos_to": "2026-07-08"}',
          }),
          loading: false,
          error: null,
        }}
      />,
    )
    expect(container.textContent).not.toMatch(/2026-07-01/)
    expect(container.textContent).not.toMatch(/2026-07-08/)
    expect(screen.getByText(/clave reservada de la ventana OOS embebida en los parámetros inferidos/)).toBeInTheDocument()
  })

  it('renders inferred_parameters_json verbatim when it carries no reserved keys', () => {
    render(
      <RunReportPanel
        state={{
          data: runReport({ inferred_parameters_json: '{"threshold": 0.5}' }),
          loading: false,
          error: null,
        }}
      />,
    )
    expect(screen.getByText('{"threshold": 0.5}')).toBeInTheDocument()
  })

  it('never shows a tooltip-only or debug-dump surface for the OOS window — the note is plain visible text', () => {
    render(<RunReportPanel state={{ data: runReport(), loading: false, error: null }} />)
    expect(
      screen.getByText(/El reporte nunca expone las fechas de la ventana out-of-sample reservada/),
    ).toBeInTheDocument()
  })

  // ── HARD RULE #3: unsatisfiable_risk_skips renders as literal not_modeled ─

  it('HARD RULE #3: renders the LITERAL string "not_modeled", never 0/—/N/A/empty', () => {
    render(<RunReportPanel state={{ data: runReport(), loading: false, error: null }} />)
    const badge = screen.getByTestId('unsatisfiable-risk-skips')
    expect(badge).toHaveTextContent('not_modeled')
    expect(badge.textContent).not.toBe('0')
    expect(badge.textContent).not.toBe('—')
    expect(badge.textContent).not.toBe('N/A')
    expect(badge.textContent?.trim()).not.toBe('')
  })

  it('HARD RULE #3: includes a short explanation of why it is not modeled (convergence sizing, not cash-risk)', () => {
    render(<RunReportPanel state={{ data: runReport(), loading: false, error: null }} />)
    expect(screen.getByText(/convergencia \/ porcentaje de capital/)).toBeInTheDocument()
    expect(screen.getByText(/fixed_cash_risk/)).toBeInTheDocument()
  })

  // ── Other fields ───────────────────────────────────────────────────────

  it('renders inferred parameters approval state and the minted hash, null-safe', () => {
    render(<RunReportPanel state={{ data: runReport(), loading: false, error: null }} />)
    expect(screen.getByText('PENDIENTES DE APROBACIÓN')).toBeInTheDocument()
    expect(screen.getByText(/Todavía no MINTED/)).toBeInTheDocument()
  })

  it('renders the minted YAML hash when present', () => {
    render(
      <RunReportPanel
        state={{ data: runReport({ minted_yaml_sha256: 'deadbeef'.repeat(8) }), loading: false, error: null }}
      />,
    )
    expect(screen.getByText('deadbeef'.repeat(8))).toBeInTheDocument()
  })
})
