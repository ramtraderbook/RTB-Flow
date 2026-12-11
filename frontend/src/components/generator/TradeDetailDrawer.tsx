import { useEffect } from 'react'
import useStrategyEquityCurve from '../../hooks/useStrategyEquityCurve'
import EquityCurveChart from './EquityCurveChart'
import {
  formatNumber,
  formatPrice,
  formatPct,
  formatTimestamp,
  formatDuration,
} from '../../utils/formatNumber'

const C = {
  border: '#1e293b',
  text: '#e2e8f0',
  muted: '#94a3b8',
  dim: '#475569',
  green: '#22c55e',
  red: '#ef4444',
  yellow: '#f59e0b',
  purple: '#a855f7',
  cyan: '#22d3ee',
}
// Nearby lighter violet. #a855f7 on its 0x18 tint (#1c172c) is 4.39:1.
const EXIT_RESIDUAL = '#c084fc'

const pnlColor = (v) => v == null ? C.muted : v > 0 ? C.green : v < 0 ? C.red : C.muted
const directionColor = (d) => d === 'LONG' ? C.green : d === 'SHORT' ? C.red : C.muted
const marketModeColor = (m) => ({
  TRENDING_BULLISH: C.green,
  TRENDING_BEARISH: C.red,
  RANGE: C.yellow,
  TRANSITION: C.purple,
}[m] || C.muted)
const exitReasonColor = (r = '') => {
  if (r.includes('take_profit')) return C.green
  if (r.includes('stop') || r.includes('loss')) return C.red
  if (r.includes('trail')) return C.cyan
  if (r.includes('context') || r.includes('exhaustion') || r.includes('max_hold')) return C.yellow
  if (r.includes('breakeven')) return C.muted
  return EXIT_RESIDUAL
}

function money(value, { sign = false, negative = false } = {}) {
  if (value == null || isNaN(value)) return '—'
  const n = negative ? -Math.abs(Number(value)) : Number(value)
  const prefix = sign && n >= 0 ? '+' : ''
  return `${prefix}$${formatNumber(n, 2)}`
}

function Badge({ children, color, residual = false }) {
  return (
    <span className={residual ? 'gen-exit-residual' : undefined} style={{
      color,
      background: `${color}18`,
      border: `1px solid ${color}44`,
      borderRadius: 4,
      padding: '2px 6px',
      fontSize: 10,
      fontWeight: 700,
      whiteSpace: 'nowrap',
    }}>
      {children}
    </span>
  )
}

function Section({ title, children }) {
  return (
    <section className="bg-panel-alt border border-border" style={{ borderRadius: 6, padding: 10 }}>
      <div className="text-fg-muted" style={{ fontSize: 10, fontWeight: 700, letterSpacing: '0.08em', marginBottom: 8 }}>
        {title}
      </div>
      {children}
    </section>
  )
}

function Field({ label, value, color = C.text, strong = false }) {
  return (
    <div style={{ display: 'flex', justifyContent: 'space-between', gap: 12, padding: '3px 0' }}>
      <span style={{ color: C.muted }}>{label}</span>
      <span style={{ color, fontWeight: strong ? 800 : 500, textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{value}</span>
    </div>
  )
}

function ExcursionBar({ label, value, color, scaleMax, negative = false }) {
  const v = Number(value || 0)
  const ratio = scaleMax > 0 ? Math.abs(v) / scaleMax : 0
  const width = Math.max(4, Math.min(100, ratio * 100))
  return (
    <div style={{ marginBottom: 8 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
        <span className="text-fg-dim">{label}</span>
        <span style={{ color }}>{money(value, { sign: !negative })}</span>
      </div>
      <div className="border border-border" style={{ height: 8, background: '#020617', borderRadius: 999, overflow: 'hidden' }}>
        <div style={{ height: '100%', width: `${width}%`, background: color, opacity: 0.9 }} />
      </div>
    </div>
  )
}

export default function TradeDetailDrawer({ trade, strategyId, onClose }) {
  const { curve, loading, error } = useStrategyEquityCurve(strategyId)

  useEffect(() => {
    if (!trade) return undefined
    const onKey = (event) => {
      if (event.key === 'Escape') onClose?.()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [trade, onClose])

  if (!trade) return null

  const exitColor = pnlColor(trade.pnl_net)
  const conv = trade.convergence_score == null ? '—' : `${trade.convergence_score} / 8`

  return (
    <div
      style={{ position: 'fixed', inset: 0, zIndex: 140, background: 'rgba(2,6,23,0.45)', animation: 'rtbDrawerFade 150ms ease-out' }}
      onClick={(event) => {
        event.stopPropagation()
        if (event.target === event.currentTarget) onClose?.()
      }}
    >
      <style>{`
        @keyframes rtbDrawerIn { from { transform: translateX(100%); } to { transform: translateX(0); } }
        @keyframes rtbDrawerFade { from { opacity: 0; } to { opacity: 1; } }
      `}</style>
      <aside
        className="bg-panel border-l border-border text-fg"
        style={{
          position: 'absolute',
          top: 0,
          right: 0,
          width: 'min(480px, 96vw)',
          height: '100%',
          boxShadow: '-18px 0 40px rgba(0,0,0,0.45)',
          fontFamily: 'monospace',
          overflowY: 'auto',
          padding: 16,
          animation: 'rtbDrawerIn 200ms ease-out',
        }}
        onClick={(event) => event.stopPropagation()}
      >
        <header style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
          <div>
            <div className="text-fg" style={{ fontSize: 14, fontWeight: 800 }}>Trade #{trade.trade_idx}</div>
            <div className="text-fg-muted gen-trade-id" style={{ fontSize: 12, color: '#A7B3D0' }}>ID {trade.trade_id ?? trade.id}</div>
          </div>
          <button onClick={onClose} className="border border-border text-fg-dim" style={{ background: 'transparent', borderRadius: 4, padding: '4px 8px', cursor: 'pointer' }}>✕</button>
        </header>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <Section title="Resumen">
            <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
              <Badge color={directionColor(trade.direction)}>{trade.direction || '—'}</Badge>
              <Badge color={exitReasonColor(trade.exit_reason)} residual={exitReasonColor(trade.exit_reason) === EXIT_RESIDUAL}>{trade.exit_reason || '—'}</Badge>
              <Badge color={marketModeColor(trade.market_mode)}>{trade.market_mode || '—'}</Badge>
              {trade.is_partial && <Badge color={C.yellow}>Parcial</Badge>}
              <Badge color={C.cyan}>Conv {conv}</Badge>
            </div>
          </Section>

          <Section title="Precios y tiempos">
            <Field label="Entry" value={`${formatTimestamp(trade.entry_time)}  ${formatPrice(trade.entry_price)}`} color={C.cyan} />
            <Field label="Exit" value={`${formatTimestamp(trade.exit_time)}  ${formatPrice(trade.exit_price)}`} color="#a5b4fc" />
            <Field label="Duración" value={formatDuration(trade.duration_seconds)} />
          </Section>

          <Section title="PnL">
            <Field label="Gross" value={money(trade.pnl_gross, { sign: true })} color={C.muted} />
            <Field label="Entry fee" value={money(trade.entry_fee, { negative: true })} color="#fca5a5" />
            <Field label="Exit fee" value={money(trade.exit_fee, { negative: true })} color="#fca5a5" />
            <Field label="Total fees" value={money(trade.fees, { negative: true })} color="#fca5a5" />
            <div className="bg-border" style={{ height: 1, margin: '6px 0' }} />
            <Field label="PnL Net" value={`${money(trade.pnl_net, { sign: true })}  (${formatPct(trade.pnl_pct)})`} color={pnlColor(trade.pnl_net)} strong />
          </Section>

          <Section title="Excursiones (USDT)">
            {(() => {
              const mfe = Number(trade.max_favorable || 0)
              const mae = Number(trade.max_adverse || 0)
              const scaleMax = Math.max(Math.abs(mfe), Math.abs(mae)) || 1
              return (
                <>
                  <ExcursionBar label="MFE" value={mfe} color={C.green} scaleMax={scaleMax} />
                  <ExcursionBar label="MAE" value={mae} color={C.red} scaleMax={scaleMax} negative />
                  <Field label="PnL final" value={`${money(trade.pnl_net, { sign: true })}  (${formatPct(trade.pnl_pct)})`} color={pnlColor(trade.pnl_net)} />
                </>
              )
            })()}
          </Section>

          <Section title="Posición">
            <Field label="Size" value={formatPrice(trade.position_size_usdt)} />
            <Field label="Leverage" value={trade.leverage == null ? '—' : `${trade.leverage}x`} />
            <Field label="Parcial" value={trade.is_partial ? 'Sí' : 'No'} color={trade.is_partial ? C.yellow : C.muted} />
          </Section>

          <Section title="Equity curve">
            {loading && <div style={{ color: C.dim, padding: 12 }}>Cargando equity curve...</div>}
            {error && <div style={{ color: '#fca5a5', padding: 12 }}>{error}</div>}
            {!loading && !error && (
              <EquityCurveChart
                curve={curve}
                entryTime={trade.entry_time}
                exitTime={trade.exit_time}
                exitColor={exitColor}
              />
            )}
          </Section>
        </div>
      </aside>
    </div>
  )
}
