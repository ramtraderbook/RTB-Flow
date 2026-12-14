import './DetailPanel.css'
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
import HelpPopover from './HelpPopover'
import { rejectionCount, MIN_NOTIONAL_USDT } from './minNotional'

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

const wrColor    = (v: any) => v >= 55 ? 'var(--color-positive-bright)' : v >= 45 ? 'var(--color-warning-bright)' : 'var(--color-negative-bright)'
const ddColor    = (v: any) => { const a = Math.abs(v || 0); return a < 5 ? 'var(--color-positive-bright)' : a < 10 ? 'var(--color-warning-bright)' : 'var(--color-negative-bright)' }
const fitColor   = (v: any) => v >= 0.6 ? 'var(--color-positive-bright)' : v >= 0.4 ? 'var(--color-warning-bright)' : 'var(--color-negative-bright)'
const sharpeColor= (v: any) => v >= 1 ? 'var(--color-positive-bright)' : v >= 0 ? 'var(--color-warning-bright)' : 'var(--color-negative-bright)'
const tokenPfColor = (v: any) => ({
  '#4ade80': 'var(--color-positive-bright)',
  '#fbbf24': 'var(--color-warning-bright)',
  '#f87171': 'var(--color-negative-bright)',
  '#94a3b8': 'var(--color-text-secondary)',
}[pfColor(v)] || 'var(--color-text-secondary)')
const pnlColor   = (v: any) => (v || 0) >= 0 ? 'var(--color-positive-bright)' : 'var(--color-negative-bright)'

function fmtLabel(ms: any) {
  if (!ms) return ''
  try {
    const d = new Date(ms)
    return Number.isNaN(d.getTime()) ? '' : d.toISOString().slice(0, 10)
  } catch { return '' }
}

// ── Tooltip del gráfico ───────────────────────────────────────────────────────

function ChartTooltip({ active, payload }: { active?: any; payload?: any }) {
  if (!active || !payload || !payload.length) return null
  const pt = payload[0]?.payload || {}
  return (
    <div style={{
      background: 'var(--color-panel-alt)',
      border: '1px solid var(--color-border-row)',
      borderRadius: 4,
      padding: '6px 10px',
      fontFamily: 'monospace',
      fontSize: 11,
      minWidth: 120,
    }}>
      {pt.label && <div style={{ color: 'var(--color-text-secondary)', marginBottom: 3 }}>{pt.label}</div>}
      <div style={{ color: 'var(--color-focus-ring)' }}>Equity: <b>${fmt(pt.equity)}</b></div>
      {pt.drawdown_pct != null && (
        <div style={{ color: pt.drawdown_pct < -5 ? 'var(--color-negative-bright)' : 'var(--color-warning-bright)' }}>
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
      background: 'var(--color-panel-alt)',
      border: '1px solid var(--color-border-row)',
      borderRadius: 4,
      padding: '6px 10px',
    }}>
      <div style={{ color: 'var(--color-text-secondary)', fontSize: 11, marginBottom: 2 }}>{label}</div>
      <div style={{ color: color || 'var(--color-text)', fontWeight: 'bold', fontSize: 12, fontFamily: 'monospace' }}>
        {value}
      </div>
    </div>
  )
}

// ── Sección 1: Métricas ───────────────────────────────────────────────────────

function MetricsGrid({ s, fit, auto }: { s: any; fit?: any; auto?: boolean }) {
  const noTrades = !!auto && (s.total_trades == null || s.total_trades === 0)
  const noTradeValue = (value: any) => noTrades ? <span title="sin trades" aria-label="sin trades">—</span> : value
  const rows = [
    [
      { label: 'Net Profit',      value: `$${fmt(s.net_profit)}`,              color: pnlColor(s.net_profit) },
      { label: 'Profit Factor',   value: noTradeValue(fmtRatio(s.profit_factor)),            color: tokenPfColor(s.profit_factor) },
      { label: 'Win Rate',        value: noTradeValue(fmtPct(s.win_rate)),                   color: wrColor(s.win_rate) },
      { label: 'Max Drawdown',    value: noTradeValue(auto ? fmtPct(s.max_drawdown_pct) : `${fmt(s.max_drawdown_pct, 1)}%`),     color: ddColor(s.max_drawdown_pct) },
    ],
    [
      { label: 'Ret / DD',        value: noTradeValue(fmt(s.ret_dd_ratio)),                  color: (s.ret_dd_ratio || 0) > 0 ? 'var(--color-focus-ring)' : 'var(--color-text-secondary)' },
      { label: 'Sharpe',          value: fmt(fit?.sharpe),                     color: sharpeColor(fit?.sharpe) },
      { label: 'Sortino',         value: fmtRatio(fit?.sortino),               color: isInfMetric(fit?.sortino) ? (fit?.sortino < 0 ? 'var(--color-negative-bright)' : 'var(--color-positive-bright)') : sharpeColor(fit?.sortino) },
      { label: 'Stability (R²)',  value: fmt(fit?.stability, 3),               color: (fit?.stability || 0) > 0.7 ? 'var(--color-positive-bright)' : 'var(--color-warning-bright)' },
    ],
    [
      { label: 'Trades',          value: s.total_trades ?? '—',                color: (s.total_trades || 0) >= 30 ? 'var(--color-text)' : 'var(--color-warning-bright)' },
      { label: 'Avg Trade',       value: `$${fmt(fit?.avg_trade_pnl)}`,        color: pnlColor(fit?.avg_trade_pnl) },
      { label: 'Avg Duration',    value: fit?.avg_duration_minutes ? `${fmt(fit.avg_duration_minutes, 0)}m` : '—', color: 'var(--color-text)' },
      { label: 'Payout Ratio',    value: fmt(fit?.payout_ratio),               color: 'var(--color-text)' },
    ],
    [
      { label: 'Stagnation',      value: noTradeValue(fmtPct(s.stagnation_pct)),             color: (s.stagnation_pct || 0) < 30 ? 'var(--color-text)' : 'var(--color-warning-bright)' },
      { label: 'Max Consec Loss', value: fit?.max_consecutive_losses ?? '—',   color: (fit?.max_consecutive_losses || 0) <= 5 ? 'var(--color-text)' : 'var(--color-warning-bright)' },
      { label: 'Period (days)',   value: fit?.period_days ?? '—',              color: 'var(--color-text)' },
      { label: 'Fitness Score',   value: fmt(s.fitness_score, 3),              color: fitColor(s.fitness_score) },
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

function MetricsComparison({ strategy, approval, auto }: { strategy: any; approval: any; auto?: boolean }) {
  const checks = Array.isArray(approval.checks) ? approval.checks : []
  const observed = (filter: string) => checks.find((check: any) => check.filter === filter)?.observed
  const rows = [
    ['Profit factor', strategy?.profit_factor, observed('min_profit_factor')],
    ['Win rate', strategy?.win_rate, observed('min_win_rate')],
    ['Drawdown máximo', strategy?.max_drawdown_pct, observed('max_drawdown_pct')],
    ['Operaciones', strategy?.total_trades, observed('min_trades')],
    ['Beneficio neto', strategy?.net_profit, null],
  ]
  const value = (v: any) => v == null ? 'Sin datos · requiere backend' : fmtRatio(v)
  const noScreeningTrades = !!auto && (strategy?.total_trades == null || strategy.total_trades === 0)
  const noReplayTrades = !!auto && observed('min_trades') === 0
  return <section className="gen-detail-card auto-comparison" aria-label="Comparación">
    <SectionHeader title="Comparación de métricas" />
    <div className="auto-table-scroll"><table aria-label="Comparación de métricas">
      <thead><tr><th>Indicador</th><th>Cribado aprox.</th><th>Replay Nautilus</th></tr></thead>
      <tbody>{rows.map(([label, screening, replay]) => <tr key={label}>
        <th scope="row">{label}</th><td>{noScreeningTrades && ['Profit factor', 'Win rate', 'Drawdown máximo'].includes(label) ? <span title="sin trades">—</span> : value(screening)}</td><td>{noReplayTrades && ['Profit factor', 'Win rate', 'Drawdown máximo'].includes(label) ? <span title="sin trades">—</span> : value(replay)}</td>
      </tr>)}</tbody>
    </table></div>
    <p>Replay: no implica rentabilidad.<HelpPopover label="Ayuda: Comparación de métricas">Replay: valores observados en los filtros del veredicto; no implica rentabilidad.</HelpPopover></p>
  </section>
}

// ── Sección 2: Equity Curve ───────────────────────────────────────────────────

function EquityCurveChart({ equityCurve, initialCapital }: { equityCurve?: any[]; initialCapital?: any }) {
  const data = useMemo(() => {
    if (!equityCurve || equityCurve.length === 0) return []
    const step = Math.max(1, Math.floor(equityCurve.length / 300))
    return equityCurve
      .filter((_: any, i: number) => i % step === 0 || i === equityCurve.length - 1)
      .map((pt: any) => ({
        ...pt,
        label: fmtLabel(pt.timestamp),
      }))
  }, [equityCurve])

  if (data.length === 0) {
    return (
      <div style={{ textAlign: 'center', color: 'var(--color-text-secondary)', padding: '24px 0', fontSize: 11 }}>
        Sin datos · requiere backend
      </div>
    )
  }

  const minEq = Math.min(...data.map((d) => d.equity))
  const maxEq = Math.max(...data.map((d) => d.equity))
  const padding = (maxEq - minEq) * 0.05 || 1
  const yMin = Math.floor(minEq - padding)
  const yMax = Math.ceil(maxEq + padding)

  const lastEquity = data[data.length - 1]?.equity
  const equityColor = (lastEquity || 0) >= initialCapital ? 'var(--color-positive-bright)' : 'var(--color-negative-bright)'

  return (
    <ResponsiveContainer width="100%" height={180}>
      <AreaChart data={data} margin={{ top: 4, right: 4, bottom: 0, left: 0 }}>
        <defs>
          <linearGradient id="dpEquityGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%"  stopColor={equityColor} stopOpacity={0.25} />
            <stop offset="95%" stopColor={equityColor} stopOpacity={0} />
          </linearGradient>
        </defs>
        <CartesianGrid strokeDasharray="3 3" stroke="var(--color-border-row)" />
        <XAxis
          dataKey="label"
          stroke="var(--color-border)"
          tick={{ fill: 'var(--color-text-secondary)', fontSize: 11 }}
          interval="preserveStartEnd"
        />
        <YAxis
          stroke="var(--color-border)"
          tick={{ fill: 'var(--color-text-secondary)', fontSize: 11 }}
          domain={[yMin, yMax]}
          tickFormatter={(v) => `$${formatNumber(v, 0)}`}
          width={52}
        />
        <ReferenceLine y={initialCapital} stroke="var(--color-border)" strokeDasharray="3 3" />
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

function ExitReasonsPanel({ exitReasons }: { exitReasons?: any }) {
  if (!exitReasons || Object.keys(exitReasons).length === 0) {
    return (
      <div style={{ color: 'var(--color-text-secondary)', fontSize: 11, padding: '8px 0' }}>
        Sin datos · requiere backend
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
        const reasonLabel = reason
          .replace(/_/g, ' ')
          .replace(/\b\w/g, (c) => c.toUpperCase())

        return (
          <div key={reason}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 2 }}>
              <span style={{ color: 'var(--color-text-secondary)', fontSize: 11, fontFamily: 'monospace' }}>
                {reasonLabel}
              </span>
              <div style={{ display: 'flex', gap: 10, fontSize: 11, fontFamily: 'monospace' }}>
                <span style={{ color: 'var(--color-text-secondary)' }}>{stats.count} trades</span>
                <span style={{ color: wrC }}>WR {fmt(stats.win_rate, 1)}%</span>
                <span style={{ color: pnlC }}>PnL {fmtSign(stats.total_pnl)}</span>
              </div>
            </div>
            <div style={{ background: 'var(--color-border-row)', borderRadius: 2, height: 6, overflow: 'hidden' }}>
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

function YamlPanel({ yaml, strategyId, strategyName, onClose, saveBlocked }: { yaml?: any; strategyId?: any; strategyName?: any; onClose?: any; saveBlocked?: boolean }) {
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
    if (saving || saveBlocked) return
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
        <button style={btnStyle('var(--color-focus-ring)')} onClick={handleCopy}>
          {copied ? 'Copiado!' : 'Copiar'}
        </button>
        <button
          style={btnStyle('var(--color-text-secondary)')}
          onClick={() => downloadYaml(strategyId, strategyName)}
        >
          Descargar YAML
        </button>
        <button
          style={btnStyle(confirmSave ? 'var(--color-warning-bright)' : saving ? 'var(--color-text-secondary)' : 'var(--color-positive-bright)')}
          onClick={handleSave}
          disabled={saving || saveBlocked}
        >
          {saving ? '...' : confirmSave ? 'Confirmar Save' : 'Save en Prod'}
        </button>
        <button style={{ ...btnStyle('var(--color-text-secondary)'), marginLeft: 'auto' }} onClick={onClose}>
          Cerrar
        </button>
      </div>

      {/* Código YAML */}
      <div className="border border-border text-fg-dim" style={{
        background: 'var(--color-panel-alt)',
        borderRadius: 4,
        padding: '10px 12px',
        fontFamily: 'monospace',
        fontSize: 11,
        maxHeight: 260,
        overflowY: 'auto',
        whiteSpace: 'pre',
        lineHeight: 1.5,
      }}>
        {yaml || 'Sin datos · requiere backend'}
      </div>
    </div>
  )
}

function btnStyle(color: any): Record<string, any> {
  return {
    background: 'transparent',
    border: '1px solid var(--color-border)',
    borderRadius: 3,
    color,
    padding: '0 10px',
    minHeight: 28,
    fontFamily: 'monospace',
    fontSize: 11,
    cursor: 'pointer',
  }
}

// ── Sección header ────────────────────────────────────────────────────────────

function SectionHeader({ title }: { title?: any }) {
  return (
    <div style={{
      color: 'var(--color-text-secondary)',
      fontSize: 11,
      fontWeight: 'bold',
      letterSpacing: '0.1em',
      textTransform: 'uppercase',
      marginBottom: 8,
      paddingBottom: 4,
      borderBottom: '1px solid var(--color-border-row)',
    }}>
      {title}
    </div>
  )
}

// ── Componente principal ──────────────────────────────────────────────────────

export default function DetailPanel({ strategy, onClose, initialCapital = 500, saveBlocked = false, auto = false }: { strategy?: any; onClose?: any; initialCapital?: any; saveBlocked?: boolean; auto?: boolean }) {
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

      {resultClass === 'VALIDATED' && <p className="auto-notice">VALIDATED: no implica aprobación ni rentabilidad.<HelpPopover label="Ayuda: VALIDATED">VALIDATED indica un Replay fresco acotado; no implica aprobación ni rentabilidad.</HelpPopover></p>}

      {/* SCREENING warning — PnL/WR are approximate on the cache path */}
      {isScreening && (
        <div
          style={{
            marginBottom: 12,
            padding: '6px 10px',
            borderRadius: 4,
            background: 'var(--color-surface-2)',
            border: '1px solid var(--color-warning)',
            color: 'var(--color-warning-bright)',
            fontSize: 11,
            lineHeight: 1.4,
          }}
        >
          <span
            style={{
              display: 'inline-block',
              padding: '0px 4px',
              borderRadius: 2,
              background: 'var(--color-surface-3)',
              border: '1px solid var(--color-warning)',
              color: 'var(--color-warning-bright)',
              fontSize: 11,
              fontWeight: 'bold',
              letterSpacing: '0.04em',
              marginRight: 6,
            }}
          >
            SCREENING
          </span>
          Net Profit, Win Rate and per-trade PnL are APPROXIMATE (5m bar-close, not
          tick-by-tick). Re-run a fresh replay to confirm edge before promoting.
        </div>
      )}

      {/* LIQUIDATED banner — the account was wiped out during this backtest */}
      {liquidated && (
        <div
          style={{
            marginBottom: 12,
            padding: '6px 10px',
            borderRadius: 4,
            background: 'var(--color-surface-2)',
            border: '1px solid var(--color-negative)',
            color: 'var(--color-text)',
            fontSize: 11,
            lineHeight: 1.4,
          }}
        >
          <span
            style={{
              display: 'inline-block',
              padding: '0px 4px',
              borderRadius: 2,
              background: 'var(--color-surface-3)',
              border: '1px solid var(--color-negative)',
              color: 'var(--color-text)',
              fontSize: 11,
              fontWeight: 'bold',
              letterSpacing: '0.04em',
              marginRight: 6,
            }}
          >
            💀 LIQUIDATED
          </span>
          The account was LIQUIDATED (equity floored to zero) during this backtest — a
          wipeout, not a recoverable drawdown. Discard this strategy.
        </div>
      )}

      <section className="gen-detail-card gen-auto-metrics auto-metrics" aria-label={isScreening ? 'Cribado (aproximado)' : 'Métricas'}>
        <SectionHeader title={isScreening ? 'Cribado (aproximado) · aprox. (Cribado)' : 'Métricas'} />
        {isScreening && <p>Cribado aprox. · no es aprobación financiera.<HelpPopover label="Ayuda: Cribado aproximado">Las métricas del Cribado son aproximadas y no constituyen aprobación financiera.</HelpPopover></p>}
        {auto && (rejectionCount(strategy) ?? 0) > 0 && <p>{rejectionCount(strategy)?.toLocaleString('es-AR')} entradas rechazadas por mínimo de {MIN_NOTIONAL_USDT} USDT</p>}
        <MetricsGrid s={strategy} fit={fit} auto={auto} />
      </section>

      {isScreening && hasApproval && <MetricsComparison strategy={strategy} approval={approval} auto={auto} />}

      {(hasApproval || replayRunId) && <section className="gen-detail-card auto-replay" aria-label="Replay Nautilus (fresco)">
        <SectionHeader title="Replay Nautilus (fresco)" />
        {hasApproval ? <ReplayApprovalTable approval={approval} /> : <p>Replay vinculado: {replayRunId} · veredicto no disponible.</p>}
      </section>}

      <section className="gen-detail-card auto-equity" aria-label="Equity Curve">
        <SectionHeader title={isScreening ? 'Equity Curve · aprox. (Cribado)' : 'Equity Curve'} />
        <EquityCurveChart equityCurve={equityCurve} initialCapital={initialCapital} />
      </section>

      <section className="gen-detail-card auto-exits" aria-label="Exit Reasons">
        <SectionHeader title={isScreening ? 'Exit Reasons · aprox. (Cribado)' : 'Exit Reasons'} />
        <ExitReasonsPanel exitReasons={exitReasons} />
      </section>

      <section className="gen-detail-card auto-trades" aria-label="Operaciones">
        <SectionHeader title={isScreening ? 'Operaciones · aprox. (Cribado)' : 'Operaciones'} />
        <button type="button" className="gen-results-detail" onClick={() => setShowTrades(!showTrades)}>{showTrades ? 'Ocultar operaciones' : 'Ver operaciones'}</button>
        {showTrades && <StrategyTradesPanel strategyId={strategy?.id} strategyName={strategy?.strategy_name} onClose={() => setShowTrades(false)} />}
      </section>

      <section className="gen-detail-card auto-yaml" aria-label="Estrategia YAML">
        <SectionHeader title="Estrategia YAML" />
        <YamlPanel
          saveBlocked={saveBlocked}
          yaml={strategy?.yaml_content}
          strategyId={strategy?.id}
          strategyName={strategy?.strategy_name}
          onClose={onClose}
        />
      </section>
    </div>
  )
}
