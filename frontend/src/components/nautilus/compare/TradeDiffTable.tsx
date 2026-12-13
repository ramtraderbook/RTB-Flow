/**
 * TradeDiffTable — trade-by-trade backtest vs paper diff.
 *
 * Mirrors TradesDetailTable.tsx's column set, monospace dark-theme styling and
 * small color helpers (duplicated locally per design ADR-D3 — do NOT edit
 * TradesDetailTable.tsx, it is the hot live panel).
 *
 * Matched pairs render as two stacked sub-rows (backtest / paper) with
 * per-field divergence highlighting. Unmatched trades render in a visually
 * distinct section as explicit fidelity red-flag rows (spec REQ-005).
 */
import type { CSSProperties } from 'react'
import { formatNumber } from '../../../utils/format'
import { formatTimestamp, formatDuration, formatPnl, formatPct } from '../../../utils/formatNumber'

// ── Tunable divergence thresholds (design ADR-D4 / spec 4.2, 4.3) ──────────
export const PRICE_DIVERGENCE_PCT = 0.1 // % of backtest price
export const PNL_DIVERGENCE_PCT = 5 // % relative difference on pnl_net/pnl_pct

// ── Duplicated color helpers (mirrors TradesDetailTable.tsx) ───────────────

const dirColor = (d) => {
  const s = (d || '').toUpperCase()
  return s === 'LONG' ? '#22c55e' : s === 'SHORT' ? '#f43f5e' : '#94a3b8'
}

const pnlColor = (v) => {
  if (v == null || isNaN(v)) return '#94a3b8'
  return v > 0 ? '#22c55e' : v < 0 ? '#f43f5e' : '#94a3b8'
}

const reasonColor = (r) => {
  if (!r) return '#94a3b8'
  if (r.includes('take_profit')) return '#22c55e'
  if (r.includes('stop') || r.includes('loss')) return '#f43f5e'
  if (r.includes('trail')) return '#22d3ee'
  if (r.includes('context') || r.includes('exhaustion') || r.includes('max_hold')) return '#f59e0b'
  if (r.includes('breakeven')) return '#94a3b8'
  return '#a78bfa'
}

function fmtPrice(v) {
  if (v == null || isNaN(v)) return '—'
  return '$' + formatNumber(v, 2)
}

// ── Divergence checks ───────────────────────────────────────────────────────

function priceDiverges(a, b) {
  if (a == null || b == null || isNaN(a) || isNaN(b)) return false
  if (a === 0) return b !== 0
  return Math.abs((b - a) / a) * 100 > PRICE_DIVERGENCE_PCT
}

function pnlDiverges(a, b) {
  if (a == null || b == null || isNaN(a) || isNaN(b)) return false
  const base = Math.abs(a) < 1e-9 ? 1 : Math.abs(a)
  return Math.abs((b - a) / base) * 100 > PNL_DIVERGENCE_PCT
}

// ── Component ────────────────────────────────────────────────────────────────

export default function TradeDiffTable({ matched = [], unmatchedBacktest = [], unmatchedPaper = [] }) {
  const hasNothing = matched.length === 0 && unmatchedBacktest.length === 0 && unmatchedPaper.length === 0

  if (hasNothing) {
    return <div style={S.empty}>No hay trades para comparar</div>
  }

  return (
    <div style={S.outer}>
      {matched.length > 0 && (
        <section style={S.section}>
          <div style={S.sectionTitle}>PARES EMPAREJADOS ({matched.length})</div>
          <div style={S.pairList}>
            {matched.map((pair, i) => (
              <MatchedPairRow key={`${pair.backtestTrade.id ?? i}-${pair.paperTrade.id ?? i}`} pair={pair} />
            ))}
          </div>
        </section>
      )}

      {unmatchedBacktest.length > 0 && (
        <section style={S.section}>
          <div style={{ ...S.sectionTitle, color: '#a855f7' }}>
            SOLO BACKTEST — SIN CONTRAPARTE ({unmatchedBacktest.length})
          </div>
          <UnmatchedList trades={unmatchedBacktest} accent="#a855f7" />
        </section>
      )}

      {unmatchedPaper.length > 0 && (
        <section style={S.section}>
          <div style={{ ...S.sectionTitle, color: '#f97316' }}>
            SOLO PAPER — SIN CONTRAPARTE ({unmatchedPaper.length})
          </div>
          <UnmatchedList trades={unmatchedPaper} accent="#f97316" />
        </section>
      )}
    </div>
  )
}

function Field({ label, backtestVal, paperVal, diverges, width }) {
  return (
    <div style={{ ...S.fieldCol, width }}>
      <span style={S.fieldLabel}>{label}</span>
      <div style={{ ...S.fieldValues, ...(diverges ? S.diverge : null) }}>
        <span style={S.btVal}>{backtestVal}</span>
        <span style={S.ptVal}>{paperVal}</span>
      </div>
    </div>
  )
}

function MatchedPairRow({ pair }) {
  const { backtestTrade: b, paperTrade: p, deltas } = pair

  const priceDivEntry = priceDiverges(b.entry_price, p.entry_price)
  const priceDivExit = priceDiverges(b.exit_price, p.exit_price)
  const pnlDivNet = pnlDiverges(b.pnl_net, p.pnl_net)
  const pnlDivPct = pnlDiverges(b.pnl_pct, p.pnl_pct)
  const reasonMismatch = deltas.exit_reason_mismatch
  const entryTimeDrift = deltas.entry_time_ms !== 0
  const exitTimeDrift = deltas.exit_time_ms !== 0

  return (
    <div style={S.pairRow}>
      <div style={S.pairHeader}>
        <span style={{ color: dirColor(b.direction), fontWeight: 700 }}>{(b.direction || '—').toUpperCase()}</span>
        <span style={S.pairIds}>bt#{b.id ?? '—'} · paper#{p.id ?? '—'}</span>
      </div>
      <div style={S.fieldsRow}>
        <Field label="ENTRY $" backtestVal={fmtPrice(b.entry_price)} paperVal={fmtPrice(p.entry_price)} diverges={priceDivEntry} width={100} />
        <Field label="EXIT $" backtestVal={fmtPrice(b.exit_price)} paperVal={fmtPrice(p.exit_price)} diverges={priceDivExit} width={100} />
        <Field
          label="ENTRY TIME"
          backtestVal={formatTimestamp(b.entry_time)}
          paperVal={formatTimestamp(p.entry_time)}
          diverges={entryTimeDrift}
          width={170}
        />
        <Field
          label="EXIT TIME"
          backtestVal={formatTimestamp(b.exit_time)}
          paperVal={formatTimestamp(p.exit_time)}
          diverges={exitTimeDrift}
          width={170}
        />
        <Field
          label="PnL"
          backtestVal={<span style={{ color: pnlColor(b.pnl_net) }}>{formatPnl(b.pnl_net)}</span>}
          paperVal={<span style={{ color: pnlColor(p.pnl_net) }}>{formatPnl(p.pnl_net)}</span>}
          diverges={pnlDivNet}
          width={90}
        />
        <Field
          label="PnL %"
          backtestVal={<span style={{ color: pnlColor(b.pnl_pct) }}>{formatPct(b.pnl_pct)}</span>}
          paperVal={<span style={{ color: pnlColor(p.pnl_pct) }}>{formatPct(p.pnl_pct)}</span>}
          diverges={pnlDivPct}
          width={80}
        />
        <Field
          label="REASON"
          backtestVal={<span style={{ color: reasonColor(b.exit_reason) }}>{b.exit_reason || '—'}</span>}
          paperVal={<span style={{ color: reasonColor(p.exit_reason) }}>{p.exit_reason || '—'}</span>}
          diverges={reasonMismatch}
          width={120}
        />
        <Field label="DUR" backtestVal={formatDuration(b.duration_seconds)} paperVal={formatDuration(p.duration_seconds)} diverges={false} width={90} />
        <Field label="CONV" backtestVal={b.convergence_score ?? '—'} paperVal={p.convergence_score ?? '—'} diverges={false} width={60} />
      </div>
    </div>
  )
}

function UnmatchedList({ trades, accent }) {
  return (
    <div style={S.unmatchedList}>
      {trades.map((t, i) => (
        <div key={t.id ?? i} style={{ ...S.unmatchedRow, borderLeft: `3px solid ${accent}` }}>
          <span style={{ color: dirColor(t.direction), fontWeight: 700, width: 48 }}>{(t.direction || '—').toUpperCase()}</span>
          <span style={S.unmatchedCell}>{formatTimestamp(t.entry_time)}</span>
          <span style={S.unmatchedCell}>{fmtPrice(t.entry_price)} → {fmtPrice(t.exit_price)}</span>
          <span style={{ ...S.unmatchedCell, color: pnlColor(t.pnl_net) }}>{formatPnl(t.pnl_net)}</span>
          <span style={{ ...S.unmatchedCell, color: reasonColor(t.exit_reason) }}>{t.exit_reason || '—'}</span>
        </div>
      ))}
    </div>
  )
}

const S: Record<string, CSSProperties> = {
  outer: { fontFamily: 'monospace', fontSize: 11, display: 'flex', flexDirection: 'column', gap: 16 },
  empty: { padding: '32px 0', textAlign: 'center', color: 'var(--color-text-muted)', fontFamily: 'monospace', fontSize: 12 },
  section: { display: 'flex', flexDirection: 'column', gap: 6 },
  sectionTitle: { fontSize: 11, fontWeight: 700, letterSpacing: '0.06em', color: 'var(--color-text-secondary)' },
  pairList: { display: 'flex', flexDirection: 'column', gap: 6 },
  pairRow: {
    background: 'var(--color-panel-alt)',
    border: '1px solid var(--color-border)',
    borderRadius: 6,
    padding: '6px 10px',
  },
  pairHeader: { display: 'flex', gap: 10, alignItems: 'center', marginBottom: 4 },
  pairIds: { color: 'var(--color-text-muted)', fontSize: 10 },
  fieldsRow: { display: 'flex', flexWrap: 'wrap', gap: 10 },
  fieldCol: { display: 'flex', flexDirection: 'column', gap: 2 },
  fieldLabel: { fontSize: 9, color: 'var(--color-text-muted)', letterSpacing: '0.05em' },
  fieldValues: { display: 'flex', flexDirection: 'column', borderRadius: 3, padding: '1px 3px' },
  diverge: { background: 'rgba(244,63,94,0.12)', border: '1px solid rgba(244,63,94,0.35)' },
  btVal: { color: '#c4b5fd', fontSize: 11 },
  ptVal: { color: '#fdba74', fontSize: 11 },
  unmatchedList: { display: 'flex', flexDirection: 'column', gap: 4 },
  unmatchedRow: {
    display: 'flex',
    gap: 12,
    alignItems: 'center',
    background: 'var(--color-panel-alt)',
    borderRadius: 4,
    padding: '4px 8px',
  },
  unmatchedCell: { color: 'var(--color-text-secondary)', fontSize: 11 },
}
