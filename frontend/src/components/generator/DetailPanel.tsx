import { useState, useMemo } from 'react'
import {
  AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, ReferenceLine,
} from 'recharts'
import { formatNumber } from '../../utils/format'
import { fmtRatio, pfColor, isInfMetric, isLiquidated } from '../../utils/metricFormat'
import { useGeneratorStore } from '../../hooks/useGenerator'
import { tfColor } from '../../utils/colors'
import { ReplayApprovalTable } from './ReplayApprovalPanel'
import StrategyTradesPanel from './StrategyTradesPanel'

// ── Utilidades ────────────────────────────────────────────────────────────────
// Infinite-metric handling (fmtRatio / pfColor / isInfMetric) and the LIQUIDATED
// reader (isLiquidated) are shared via ../../utils/metricFormat (FIX 1b/1c).

const fmt  = (v: any, d = 2) => v == null ? '—' : formatNumber(v, d)
const fmtPct = (v: any) => v == null ? '—' : `${formatNumber(v, 1)}%`
const fmtSign = (v: any, d = 2) => {
  if (v == null) return '—'
  const s = v >= 0 ? '+' : ''
  return `${s}${formatNumber(v, d)}`
}

const wrColor    = (v: any) => v >= 55 ? '#4ade80' : v >= 45 ? '#fbbf24' : '#f87171'
const ddColor    = (v: any) => { const a = Math.abs(v || 0); return a < 5 ? '#4ade80' : a < 10 ? '#fbbf24' : '#f87171' }
const fitColor   = (v: any) => v >= 0.6 ? '#4ade80' : v >= 0.4 ? '#fbbf24' : '#f87171'
const sharpeColor= (v: any) => v >= 1 ? '#4ade80' : v >= 0 ? '#fbbf24' : '#f87171'
const pnlColor   = (v: any) => (v || 0) >= 0 ? '#4ade80' : '#f87171'
const READABLE = '#c4cce4'
const READABLE_SIZE = 12

const fmtMoney = (v: any) => {
  if (v == null) return '—'
  const sign = v > 0 ? '+' : v < 0 ? '-' : ''
  return `${sign}$${formatNumber(Math.abs(v), 2)}`
}

function fmtLabel(ms: any) {
  if (!ms) return ''
  try {
    const d = new Date(ms)
    if (Number.isNaN(d.getTime())) return ''
    return d.toLocaleDateString('es-AR', { month: '2-digit', day: '2-digit', timeZone: 'UTC' })
  } catch { return '' }
}

function fmtPointInstant(ms: any) {
  if (ms == null || ms === '') return ''
  const d = new Date(ms)
  if (Number.isNaN(d.getTime())) return ''
  const dd = String(d.getUTCDate()).padStart(2, '0')
  const mo = String(d.getUTCMonth() + 1).padStart(2, '0')
  const hh = String(d.getUTCHours()).padStart(2, '0')
  const mm = String(d.getUTCMinutes()).padStart(2, '0')
  return `${dd}/${mo}/${d.getUTCFullYear()} ${hh}:${mm} UTC`
}

// ── Tooltip del gráfico ───────────────────────────────────────────────────────

function ChartTooltip({ active, payload }: { active?: any; payload?: any }) {
  if (!active || !payload || !payload.length) return null
  const pt = payload[0]?.payload || {}
  const instant = fmtPointInstant(pt.timestamp)
  return (
    <div style={{
      background: '#0f172a',
      border: '1px solid #1f2937',
      borderRadius: 4,
      padding: '6px 10px',
      fontFamily: 'monospace',
      fontSize: READABLE_SIZE,
      minWidth: 120,
    }}>
      {instant && <div style={{ color: READABLE, marginBottom: 3 }}>{instant}</div>}
      <div style={{ color: '#93c5fd' }}>Equity: <b>${fmt(pt.equity)}</b></div>
      {pt.drawdown_pct != null && (
        <div style={{ color: pt.drawdown_pct < -5 ? '#f87171' : '#fbbf24' }}>
          DD: {fmt(pt.drawdown_pct, 1)}%
        </div>
      )}
      {pt.pnl_net != null && (
        <div style={{ color: pnlColor(pt.pnl_net) }}>PnL: {fmtSign(pt.pnl_net)}</div>
      )}
    </div>
  )
}

// ── Métrica card ──────────────────────────────────────────────────────────────

function MetricCard({ label, value, color }: { label?: any; value?: any; color?: any }) {
  return (
    <div style={{
      background: '#0f172a',
      border: '1px solid #1f2937',
      borderRadius: 4,
      padding: '6px 10px',
    }}>
      <div style={{ color: READABLE, fontSize: READABLE_SIZE, marginBottom: 2 }}>{label}</div>
      <div style={{ color: color || '#e5e7eb', fontWeight: 'bold', fontSize: 13, fontFamily: 'monospace', fontVariantNumeric: 'tabular-nums' }}>
        {value}
      </div>
    </div>
  )
}

// ── Sección 1: Métricas ───────────────────────────────────────────────────────

function MetricsGrid({ s, fit }: { s: any; fit?: any }) {
  const rows = [
    [
      { label: 'Beneficio neto', value: fmtMoney(s.net_profit),             color: pnlColor(s.net_profit) },
      { label: 'Factor de beneficio', value: fmtRatio(s.profit_factor),        color: pfColor(s.profit_factor) },
      { label: 'Aciertos (%)',    value: fmtPct(s.win_rate),                   color: wrColor(s.win_rate) },
      { label: 'Drawdown máximo', value: `${fmt(s.max_drawdown_pct, 1)}%`, color: ddColor(s.max_drawdown_pct) },
    ],
    [
      { label: 'Retorno / DD',   value: fmt(s.ret_dd_ratio),                  color: (s.ret_dd_ratio || 0) > 0 ? '#93c5fd' : READABLE },
      { label: 'Sharpe',          value: fmt(fit?.sharpe),                     color: sharpeColor(fit?.sharpe) },
      { label: 'Sortino',         value: fmtRatio(fit?.sortino),               color: isInfMetric(fit?.sortino) ? (fit?.sortino < 0 ? '#f87171' : '#4ade80') : sharpeColor(fit?.sortino) },
      { label: 'Estabilidad (R²)', value: fmt(fit?.stability, 3),             color: (fit?.stability || 0) > 0.7 ? '#4ade80' : '#fbbf24' },
    ],
    [
      { label: 'Operaciones',     value: s.total_trades ?? '—',                color: (s.total_trades || 0) >= 30 ? '#e5e7eb' : '#fbbf24' },
      { label: 'Operación media', value: fmtMoney(fit?.avg_trade_pnl),       color: pnlColor(fit?.avg_trade_pnl) },
      { label: 'Duración media', value: fit?.avg_duration_minutes ? `${fmt(fit.avg_duration_minutes, 0)} min` : '—', color: '#e5e7eb' },
      { label: 'Ratio de pago',   value: fmt(fit?.payout_ratio),               color: '#e5e7eb' },
    ],
    [
      { label: 'Estancamiento',   value: fmtPct(s.stagnation_pct),             color: (s.stagnation_pct || 0) < 30 ? '#e5e7eb' : '#fbbf24' },
      { label: 'Máx. pérdidas consecutivas', value: fit?.max_consecutive_losses ?? '—', color: (fit?.max_consecutive_losses || 0) <= 5 ? '#e5e7eb' : '#fbbf24' },
      { label: 'Período (días)', value: fit?.period_days ?? '—',            color: '#e5e7eb' },
      { label: 'Puntuación de fitness', value: fmt(s.fitness_score, 3),        color: fitColor(s.fitness_score) },
    ],
  ]

  return (
    <div>
      {rows.map((row, ri) => (
        <div key={ri} style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: 4, marginBottom: 4 }}>
          {row.map((m) => (
            <MetricCard key={m.label} label={m.label} value={m.value} color={m.color} />
          ))}
        </div>
      ))}
    </div>
  )
}

// ── Sección 2: Equity Curve ───────────────────────────────────────────────────

function EquityCurveChart({ equityCurve, initialCapital }: { equityCurve?: any[]; initialCapital?: any }) {
  const data = useMemo(() => {
    if (!equityCurve || equityCurve.length === 0) return []
    const step = Math.max(1, Math.floor(equityCurve.length / 300))
    return equityCurve
      .filter((_: any, i: number) => i % step === 0 || i === equityCurve.length - 1)
      .map((pt: any, i: number) => ({
        ...pt,
        pointId: `${pt?.timestamp ?? 'na'}-${i}`,
      }))
  }, [equityCurve])

  if (data.length === 0) {
    return (
      <div style={{ textAlign: 'center', color: READABLE, padding: '24px 0', fontSize: READABLE_SIZE }}>
        Sin datos de curva de equity
      </div>
    )
  }

  const minEq = Math.min(...data.map((d) => d.equity))
  const maxEq = Math.max(...data.map((d) => d.equity))
  const padding = (maxEq - minEq) * 0.05 || 1
  const yMin = Math.floor(minEq - padding)
  const yMax = Math.ceil(maxEq + padding)

  const lastEquity = data[data.length - 1]?.equity
  const equityColor = (lastEquity || 0) >= initialCapital ? '#4ade80' : '#f87171'

  return (
    <ResponsiveContainer width="100%" height={180}>
      <AreaChart data={data} margin={{ top: 4, right: 4, bottom: 0, left: 0 }}>
        <defs>
          <linearGradient id="dpEquityGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%"  stopColor={equityColor} stopOpacity={0.25} />
            <stop offset="95%" stopColor={equityColor} stopOpacity={0} />
          </linearGradient>
        </defs>
        <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
        <XAxis
          dataKey="pointId"
          tickFormatter={(id) => fmtLabel(data.find((d) => d.pointId === id)?.timestamp)}
          stroke="#374151"
          tick={{ fill: READABLE, fontSize: READABLE_SIZE }}
          interval="preserveStartEnd"
        />
        <YAxis
          stroke="#374151"
          tick={{ fill: READABLE, fontSize: READABLE_SIZE }}
          domain={[yMin, yMax]}
          tickFormatter={(v) => `$${formatNumber(v, 0)}`}
          width={52}
        />
        <ReferenceLine y={initialCapital} stroke="#374151" strokeDasharray="3 3" />
        <Tooltip content={<ChartTooltip />} />
        <Area
          type="monotone"
          dataKey="equity"
          stroke={equityColor}
          fill="url(#dpEquityGrad)"
          strokeWidth={1.5}
          dot={false}
          isAnimationActive={false}
        />
      </AreaChart>
    </ResponsiveContainer>
  )
}

// ── Sección 3: Exit Reasons ───────────────────────────────────────────────────

const EXIT_LABELS: Record<string, string> = {
  stop_loss: 'Stop loss',
  take_profit: 'Take profit',
  take_profit_1: 'Take profit 1',
  take_profit_2: 'Take profit 2',
  trailing_stop: 'Trailing stop',
  liquidation: 'Liquidación',
  context_invalidation: 'Invalidación de contexto',
  time_exit: 'Salida por tiempo',
}

function ExitReasonsPanel({ exitReasons }: { exitReasons?: any }) {
  if (!exitReasons || Object.keys(exitReasons).length === 0) {
    return (
      <div style={{ color: READABLE, fontSize: READABLE_SIZE, padding: '8px 0' }}>
        Sin datos de motivos de salida
      </div>
    )
  }

  const entries: [string, any][] = Object.entries(exitReasons)
    .sort((a: any, b: any) => b[1].count - a[1].count)

  const maxCount = Math.max(...entries.map(([, v]) => v.count))

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
      {entries.map(([reason, stats]) => {
        const barWidth = maxCount > 0 ? (stats.count / maxCount) * 100 : 0
        const wrC = wrColor(stats.win_rate || 0)
        const pnlC = pnlColor(stats.total_pnl || 0)
        const reasonLabel = EXIT_LABELS[reason] || reason.replace(/_/g, ' ')

        return (
          <div key={reason}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 2 }}>
              <span style={{ color: READABLE, fontSize: READABLE_SIZE, fontFamily: 'monospace' }}>
                {reasonLabel}
              </span>
              <div style={{ display: 'flex', gap: 10, fontSize: READABLE_SIZE, fontFamily: 'monospace', fontVariantNumeric: 'tabular-nums' }}>
                <span style={{ color: READABLE }}>{stats.count} operaciones</span>
                <span style={{ color: wrC }}>WR {fmt(stats.win_rate, 1)}%</span>
                <span style={{ color: pnlC }}>PnL {fmtSign(stats.total_pnl)}</span>
              </div>
            </div>
            <div style={{ background: '#1f2937', borderRadius: 2, height: 6, overflow: 'hidden' }}>
              <div style={{
                height: '100%',
                width: `${barWidth}%`,
                background: pnlC,
                borderRadius: 2,
                transition: 'width 0.3s ease',
              }} />
            </div>
          </div>
        )
      })}
    </div>
  )
}

// ── Sección 4: YAML Preview ───────────────────────────────────────────────────

function YamlPanel({ yaml, strategyId, strategyName, onClose }: { yaml?: any; strategyId?: any; strategyName?: any; onClose?: any }) {
  const [copied, setCopied] = useState(false)
  const [saving, setSaving] = useState(false)
  const [confirmSave, setConfirmSave] = useState(false)
  const { saveStrategy, downloadYaml } = useGeneratorStore()

  const handleCopy = () => {
    if (!yaml) return
    navigator.clipboard.writeText(yaml).then(() => {
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    })
  }

  const handleSave = async () => {
    if (confirmSave) {
      setSaving(true)
      setConfirmSave(false)
      await saveStrategy(strategyId, strategyName)
      setSaving(false)
    } else {
      setConfirmSave(true)
      setTimeout(() => setConfirmSave((v) => v ? false : v), 3000)
    }
  }

  return (
    <div>
      {/* Botones */}
      <div style={{ display: 'flex', gap: 6, marginBottom: 8 }}>
        <button style={btnStyle('#93c5fd')} onClick={handleCopy}>
          {copied ? 'Copiado!' : 'Copiar'}
        </button>
        <button
          style={btnStyle(READABLE)}
          onClick={() => downloadYaml(strategyId, strategyName)}
        >
          Descargar YAML
        </button>
        <button
          style={btnStyle(confirmSave ? '#fbbf24' : saving ? READABLE : '#4ade80')}
          onClick={handleSave}
          disabled={saving}
        >
          {saving ? '...' : confirmSave ? 'Confirmar Save' : 'Save en Prod'}
        </button>
        <button style={{ ...btnStyle(READABLE), marginLeft: 'auto' }} onClick={onClose}>
          Cerrar
        </button>
      </div>

      {/* Código YAML */}
      <div className="border border-border text-fg-dim" style={{
        background: '#020617',
        borderRadius: 4,
        padding: '10px 12px',
        fontFamily: 'monospace',
        fontSize: READABLE_SIZE,
        color: '#e2e8f0',
        maxHeight: 260,
        overflowY: 'auto',
        whiteSpace: 'pre',
        lineHeight: 1.5,
      }}>
        {yaml || '— sin contenido —'}
      </div>
    </div>
  )
}

function btnStyle(color: any): Record<string, any> {
  return {
    background: 'transparent',
    border: `1px solid ${color}44`,
    borderRadius: 3,
    color,
    padding: '2px 8px',
    fontFamily: 'monospace',
    fontSize: READABLE_SIZE,
    cursor: 'pointer',
  }
}

// ── Sección header ────────────────────────────────────────────────────────────

function SectionHeader({ title }: { title?: any }) {
  return (
    <div style={{
      color: READABLE,
      fontSize: READABLE_SIZE,
      fontWeight: 'bold',
      letterSpacing: '0.1em',
      textTransform: 'uppercase',
      marginBottom: 8,
      paddingBottom: 4,
      borderBottom: '1px solid #1f2937',
    }}>
      {title}
    </div>
  )
}

// ── Componente principal ──────────────────────────────────────────────────────

export default function DetailPanel({ strategy, onClose, initialCapital = 500 }: { strategy?: any; onClose?: any; initialCapital?: any }) {
  // strategy = respuesta de GET /api/generator/strategies/{id}
  // Campos clave:
  //   .equity_curve_json  → lista de puntos {timestamp, equity, peak, drawdown_pct, pnl_net}
  //   .fitness_json       → dict con todos los campos de FitnessResult
  //   .yaml_content       → string YAML
  //   + columnas de la tabla: profit_factor, win_rate, max_drawdown_pct, etc.

  const fit = strategy?.fitness_json || {}
  const equityCurve = strategy?.equity_curve_json || []
  const exitReasons = fit?.exit_reasons_summary || {}
  // SCREENING guard: Net Profit / Win Rate / per-trade PnL below are APPROXIMATE
  // for cache (Cribado) runs (5m bar-close exits, not tick-by-tick). Mirror the
  // badge/warning shown in ResultsTable so this detail view can't be read as a
  // promotable result. result_class may live on the row or inside fitness_json.
  const resultClass = strategy?.result_class || fit?.result_class
  const isScreening = resultClass === 'SCREENING' || strategy?.used_cache === true || strategy?.used_cache === 1
  const approval = fit?.replay_approval ?? strategy?.replay_approval
  const hasApproval = approval?.verdict === 'APPROVED' || approval?.verdict === 'REJECTED'
  const replayRunId = fit?.promoted_to_nautilus_run_id
  const timeframe = strategy?.timeframe
  const [showTrades, setShowTrades] = useState(false)
  // FIX B3: wipeout (B4) honesty flag — surface a distinct banner when the account
  // was liquidated during the backtest. Shared reader handles the top-level flag, a
  // parsed fitness_json dict, and the raw-string fitness_json shape (FIX 1c).
  const liquidated = isLiquidated(strategy)

  return (
    <div className="gen-detail gen-auto-detail">
      <header className="gen-detail-header">
        <button type="button" className="gen-results-detail" onClick={onClose}>← Volver a resultados</button>
        <h2>{strategy?.strategy_name || '—'}</h2>
        <span className="gen-results-badge">{isScreening ? 'Cribado aprox.' : resultClass || 'Estado no informado'}</span>
        <span>{strategy?.direction || '—'}</span>
        {timeframe && <span style={{ color: tfColor(timeframe) }}>{timeframe}</span>}
        <span>ID #{strategy?.id} | {fit?.backtest_mode?.toUpperCase()}</span>
        <button type="button" className="gen-results-detail" onClick={onClose} title="Cerrar" aria-label="Cerrar detalle">✕</button>
      </header>

      {/* SCREENING warning — PnL/WR are approximate on the cache path */}
      {isScreening && (
        <div
          style={{
            marginBottom: 12,
            padding: '6px 10px',
            borderRadius: 4,
            background: '#78350f44',
            border: '1px solid #f59e0b88',
            color: '#fbbf24',
            fontSize: READABLE_SIZE,
            lineHeight: 1.4,
          }}
        >
          <span
            style={{
              display: 'inline-block',
              padding: '0px 4px',
              borderRadius: 2,
              background: '#78350f88',
              border: '1px solid #f59e0b',
              color: '#fbbf24',
              fontSize: READABLE_SIZE,
              fontWeight: 'bold',
              letterSpacing: '0.04em',
              marginRight: 6,
            }}
          >
            Cribado
          </span>
          aprox. (Cribado). Beneficio neto, tasa de acierto y PnL por operación son aproximados
          (cierre de vela de 5m, no tick a tick). Volvé a correr un Replay fresco para confirmar el edge antes de promover.
        </div>
      )}

      {/* LIQUIDATED banner — the account was wiped out during this backtest */}
      {liquidated && (
        <div
          style={{
            marginBottom: 12,
            padding: '6px 10px',
            borderRadius: 4,
            background: '#450a0a',
            border: '1px solid #ef4444',
            color: '#fca5a5',
            fontSize: READABLE_SIZE,
            lineHeight: 1.4,
          }}
        >
          <span
            style={{
              display: 'inline-block',
              padding: '0px 4px',
              borderRadius: 2,
              background: '#7f1d1d',
              border: '1px solid #ef4444',
              color: '#fca5a5',
              fontSize: READABLE_SIZE,
              fontWeight: 'bold',
              letterSpacing: '0.04em',
              marginRight: 6,
            }}
          >
            LIQUIDADA
          </span>
          La cuenta fue liquidada (el equity quedó en cero) durante este backtest: es una quiebra, no un drawdown recuperable. Descartá esta estrategia.
        </div>
      )}

      <section className="gen-detail-card gen-auto-metrics" aria-label="Métricas">
        <SectionHeader title="Métricas" />
        {isScreening && <p>aprox. (Cribado). Las métricas del Cribado son aproximadas y no constituyen aprobación financiera.</p>}
        <MetricsGrid s={strategy} fit={fit} />
      </section>

      {(hasApproval || replayRunId) && <section className="gen-detail-card" aria-label="Replay Nautilus (fresco)">
        <SectionHeader title="Replay Nautilus (fresco)" />
        {hasApproval ? <ReplayApprovalTable approval={approval} /> : <p>Replay vinculado: {replayRunId} · veredicto no disponible.</p>}
      </section>}

      <section className="gen-detail-card" aria-label="Curva de equity">
        <SectionHeader title="Curva de equity" />
        {isScreening && <p>aprox. (Cribado)</p>}
        <EquityCurveChart equityCurve={equityCurve} initialCapital={initialCapital} />
      </section>

      <section className="gen-detail-card" aria-label="Motivos de salida">
        <SectionHeader title="Motivos de salida" />
        {isScreening && <p>aprox. (Cribado)</p>}
        <ExitReasonsPanel exitReasons={exitReasons} />
      </section>

      <section className="gen-detail-card" aria-label="Operaciones">
        <SectionHeader title="Operaciones" />
        {isScreening && <p>aprox. (Cribado)</p>}
        <button type="button" className="gen-results-detail" onClick={() => setShowTrades(!showTrades)}>{showTrades ? 'Ocultar operaciones' : 'Ver operaciones'}</button>
        {showTrades && <StrategyTradesPanel strategyId={strategy?.id} strategyName={strategy?.strategy_name} onClose={() => setShowTrades(false)} />}
      </section>

      <section className="gen-detail-card" aria-label="Estrategia YAML">
        <SectionHeader title="Estrategia YAML" />
        <YamlPanel
          yaml={strategy?.yaml_content}
          strategyId={strategy?.id}
          strategyName={strategy?.strategy_name}
          onClose={onClose}
        />
      </section>
    </div>
  )
}
