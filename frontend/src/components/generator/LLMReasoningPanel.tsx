import { useMemo, useState } from 'react'
import CandidateDetailPanel from './CandidateDetailPanel'
import {
  AreaChart, Area, XAxis, YAxis, CartesianGrid, Tooltip,
  ResponsiveContainer, ReferenceLine,
} from 'recharts'
import { formatNumber } from '../../utils/format'
import { fmtRatio, pfColor } from '../../utils/metricFormat'

const READABLE = '#c4cce4'
const READABLE_SIZE = 12

const S: Record<string, any> = {
  panel: {
    background: '#0a0f1a',
    border: '1px solid #1e3a5f',
    borderRadius: 6,
    padding: '14px 16px',
    fontFamily: 'monospace',
    fontSize: 12,
    color: '#e5e7eb',
  },
  section: { marginBottom: 14 },
  header: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: 12,
    gap: 12,
  },
  title: { color: '#93c5fd', fontWeight: 'bold', fontSize: 13 },
  subtitle: { color: READABLE, fontSize: READABLE_SIZE, marginLeft: 10 },
  tabs: { display: 'flex', gap: 6, marginBottom: 10, flexWrap: 'wrap' },
  tab: (active) => ({
    background: active ? '#1e293b' : 'transparent',
    color: active ? '#f9fafb' : READABLE,
    border: '1px solid',
    borderColor: active ? '#3b82f6' : '#374151',
    borderRadius: 4,
    padding: '4px 10px',
    fontSize: READABLE_SIZE,
    fontFamily: 'monospace',
    cursor: 'pointer',
  }),
  metricGrid: {
    display: 'grid',
    gridTemplateColumns: 'repeat(4, minmax(0, 1fr))',
    gap: 6,
  },
  metricCard: {
    background: '#0f172a',
    border: '1px solid #1f2937',
    borderRadius: 4,
    padding: '6px 10px',
  },
  metricLabel: { color: READABLE, fontSize: READABLE_SIZE, marginBottom: 2 },
  metricValue: (color) => ({ color: color || '#e5e7eb', fontWeight: 'bold', fontSize: 13, fontFamily: 'monospace', fontVariantNumeric: 'tabular-nums' }),
  sectionHeader: {
    color: READABLE,
    fontSize: READABLE_SIZE,
    fontWeight: 'bold',
    letterSpacing: '0.1em',
    textTransform: 'uppercase',
    marginBottom: 8,
    paddingBottom: 4,
    borderBottom: '1px solid #1f2937',
  },
  yamlWrap: { position: 'relative' },
  yamlPre: {
    whiteSpace: 'pre',
    overflowX: 'auto',
    maxHeight: 420,
    overflowY: 'auto',
    margin: 0,
    fontSize: 11,
    lineHeight: 1.5,
    color: '#34d399',
    background: '#000',
    padding: 10,
    borderRadius: 4,
  },
  copyBtn: {
    position: 'absolute',
    top: 8,
    right: 8,
    background: '#1e293b',
    border: '1px solid #374151',
    borderRadius: 3,
    color: '#93c5fd',
    padding: '2px 8px',
    fontSize: 10,
    fontFamily: 'monospace',
    cursor: 'pointer',
  },
  failureBox: {
    background: '#2a1f0a',
    border: '1px solid #fbbf24',
    borderRadius: 4,
    padding: '8px 10px',
  },
  errorBox: {
    background: '#2a0a0a',
    border: '1px solid #f87171',
    borderRadius: 4,
    padding: '8px 10px',
    color: '#fca5a5',
    fontSize: 11,
    marginBottom: 8,
    whiteSpace: 'pre-wrap',
  },
  empty: { color: READABLE, fontSize: READABLE_SIZE, padding: '8px 0' },
  reasonRow: { display: 'flex', flexDirection: 'column', gap: 5 },
}

const fmt = (v: any, d = 2) => (v == null ? '—' : formatNumber(v, d))
const fmtPct = (v: any) => (v == null ? '—' : `${formatNumber(v, 1)}%`)
const fmtUSD = (v: any) => (v == null ? '—' : `$${formatNumber(v, 2)}`)

// pfColor imported from shared metricFormat (handles the ∞ sentinel).
const wrColor = (v: any) => (v == null ? '#6b7280' : v >= 55 ? '#4ade80' : v >= 45 ? '#fbbf24' : '#f87171')
const ddColor = (v: any) => {
  if (v == null) return '#6b7280'
  const abs = Math.abs(v)
  return abs < 5 ? '#4ade80' : abs < 10 ? '#fbbf24' : '#f87171'
}
const fitColor = (v: any) => (v == null ? '#6b7280' : v >= 0.6 ? '#4ade80' : v >= 0.4 ? '#fbbf24' : '#f87171')
const pnlColor = (v: any) => (v == null ? '#6b7280' : v >= 0 ? '#4ade80' : '#f87171')

function fmtLabel(ms: any) {
  if (!ms) return ''
  try {
    const d = new Date(ms)
    if (Number.isNaN(d.getTime())) return ''
    return d.toLocaleDateString('es-AR', { month: '2-digit', day: '2-digit', timeZone: 'UTC' })
  } catch {
    return ''
  }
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
        <div style={{ color: pnlColor(pt.pnl_net) }}>PnL: {fmt(pt.pnl_net)}</div>
      )}
    </div>
  )
}

function MetricCard({ label, value, color }: { label?: any; value?: any; color?: any }) {
  return (
    <div style={S.metricCard}>
      <div style={S.metricLabel}>{label}</div>
      <div style={S.metricValue(color)}>{value}</div>
    </div>
  )
}

function SectionHeader({ title }: { title?: any }) {
  return <div style={S.sectionHeader}>{title}</div>
}

const CRITIC_SEVERITY_COLOR: Record<string, string> = { error: '#f87171', warning: '#fbbf24', info: '#9ca3af' }

// Indica si los findings aplican a los bytes YAML guardados; nunca es aprobación.
const CRITIC_BINDING_LABEL: Record<string, string> = {
  verified: 'Findings sobre el YAML guardado (bytes verificados)',
  mismatch: 'El YAML guardado difiere del inspeccionado: findings sólo diagnósticos',
  unavailable: 'Binding del YAML no disponible: findings sólo diagnósticos',
}

function CriticIssuesPanel({ issues }: { issues: any[] }) {
  if (issues.length === 0) {
    return <div style={S.empty}>Sin observaciones del crítico</div>
  }
  return (
    <div>
      {issues.map((issue, index) => (
        <div key={`${String(issue?.code)}-${index}`} style={{ marginBottom: 6 }}>
          <span style={{ color: CRITIC_SEVERITY_COLOR[String(issue?.severity)] ?? '#9ca3af', fontWeight: 600 }}>
            {String(issue?.severity ?? '')} · {String(issue?.code ?? '')}
            {issue?.source === 'llm' ? ' · LLM (consultivo)' : ''}
          </span>
          <div>{String(issue?.evidence ?? '')}</div>
          <div style={{ opacity: 0.8 }}>{String(issue?.suggestion ?? '')}</div>
        </div>
      ))}
    </div>
  )
}

function HypothesisPanel({ hypothesis }: { hypothesis?: any }) {
  const card = hypothesis?.card
  if (!card || typeof card !== 'object' || Array.isArray(card)) {
    return <div style={S.empty}>Sin ficha de hipótesis (planner desactivado o run histórico)</div>
  }
  const fields: [string, unknown][] = [
    ['Título', card.title], ['Mecanismo', card.mechanism], ['Condición de mercado', card.market_condition],
    ['Comportamiento esperado', card.expected_behavior], ['Condición de falsación', card.falsification_condition],
    ['Dirección', card.direction], ['Horizonte', card.horizon], ['Arquetipo', card.archetype],
    ['Indicadores requeridos', card.indicator_requirements], ['Justificación de novedad', card.novelty_rationale],
    ['Riesgos', card.risks], ['Fingerprint', hypothesis.fingerprint],
  ]
  return (
    <dl style={{ margin: 0, overflowWrap: 'anywhere' }}>
      {fields.map(([label, value]) => (
        <div key={label} style={{ marginBottom: 6 }}>
          <dt style={S.metricLabel}>{label}</dt>
          <dd style={{ margin: 0, whiteSpace: 'pre-wrap' }}>
            {Array.isArray(value)
              ? value.length ? value.map((item, i) => <div key={i}>{String(item)}</div>) : '—'
              : typeof value === 'string' ? value : '—'}
          </dd>
        </div>
      ))}
    </dl>
  )
}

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
    return <div style={S.empty}>Sin datos de motivos de salida</div>
  }

  const entries: [string, any][] = Object.entries(exitReasons).sort((a: any, b: any) => (b[1]?.count || 0) - (a[1]?.count || 0))
  const maxCount = Math.max(...entries.map(([, stats]) => stats?.count || 0), 1)

  return (
    <div style={S.reasonRow}>
      {entries.map(([reason, stats]) => {
        const count = stats?.count ?? null
        const winRate = stats?.win_rate ?? null
        const totalPnl = stats?.total_pnl ?? null
        const barWidth = ((count ?? 0) / maxCount) * 100
        const label = EXIT_LABELS[reason] || reason.replace(/_/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase())
        return (
          <div key={reason}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 2 }}>
              <span style={{ color: READABLE, fontSize: READABLE_SIZE }}>{label}</span>
              <div style={{ display: 'flex', gap: 10, fontSize: READABLE_SIZE, fontVariantNumeric: 'tabular-nums' }}>
                <span style={{ color: READABLE }}>{count ?? '—'} operaciones</span>
                <span style={{ color: wrColor(winRate) }}>WR {fmtPct(winRate)}</span>
                <span style={{ color: pnlColor(totalPnl) }}>PnL {fmt(totalPnl)}</span>
              </div>
            </div>
            <div style={{ background: '#1f2937', borderRadius: 2, height: 6, overflow: 'hidden' }}>
              <div style={{ height: '100%', width: `${barWidth}%`, background: pnlColor(totalPnl), borderRadius: 2 }} />
            </div>
          </div>
        )
      })}
    </div>
  )
}

function EquityCurvePanel({ equityCurve, initialCapital }: { equityCurve?: any[]; initialCapital?: any }) {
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
    return <div style={S.empty}>Sin datos de curva de equity</div>
  }

  const minEq = Math.min(...data.map((d: any) => d.equity))
  const maxEq = Math.max(...data.map((d: any) => d.equity))
  const padding = (maxEq - minEq) * 0.05 || 1
  const yMin = Math.floor(minEq - padding)
  const yMax = Math.ceil(maxEq + padding)
  const lastEquity = data[data.length - 1]?.equity
  const equityColor = initialCapital == null ? '#94a3b8' : lastEquity >= initialCapital ? '#4ade80' : '#f87171'

  return (
    <ResponsiveContainer width="100%" height={180}>
      <AreaChart data={data} margin={{ top: 4, right: 4, bottom: 0, left: 0 }}>
        <defs>
          <linearGradient id="llmEquityGrad" x1="0" y1="0" x2="0" y2="1">
            <stop offset="5%" stopColor={equityColor} stopOpacity={0.25} />
            <stop offset="95%" stopColor={equityColor} stopOpacity={0} />
          </linearGradient>
        </defs>
        <CartesianGrid strokeDasharray="3 3" stroke="#1f2937" />
        <XAxis
          dataKey="pointId"
          tickFormatter={(id) => fmtLabel(data.find((d: any) => d.pointId === id)?.timestamp)}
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
        {initialCapital != null && <ReferenceLine y={initialCapital} stroke="#374151" strokeDasharray="3 3" />}
        <Tooltip content={<ChartTooltip />} />
        <Area
          type="monotone"
          dataKey="equity"
          stroke={equityColor}
          fill="url(#llmEquityGrad)"
          strokeWidth={1.5}
          dot={false}
          isAnimationActive={false}
        />
      </AreaChart>
    </ResponsiveContainer>
  )
}

export default function LLMReasoningPanel({ iteration, screeningDetail = false, onDownloadYaml }: { iteration?: any; screeningDetail?: boolean; onDownloadYaml?: () => void }) {
  // Candidate -> approved only through a full-window Replay (ReplayApprovalPanel).
  const [tab, setTab] = useState('overview')

  const breakdown = useMemo(() => iteration?.metrics || {}, [iteration])
  if (!iteration) return null

  const exitReasons = iteration.exit_reasons_json || breakdown.exit_reasons_summary || {}
  const equityCurve = iteration.equity_curve_json || []
  const failures = iteration.fitness_failures || breakdown.filter_failures || breakdown.failures || []
  const hasYaml = !!iteration.yaml_content
  const hasReasoning = !!iteration.llm_reasoning
  const hasFailures = !!(iteration.error_msg || failures.length)

  const availableTabs = [
    { key: 'overview', label: 'Resumen' },
    ...(hasYaml ? [{ key: 'yaml', label: 'YAML' }] : []),
    ...(hasFailures ? [{ key: 'failures', label: 'Fallos' }] : []),
    ...(hasReasoning ? [{ key: 'reasoning', label: 'Razonamiento' }] : []),
  ]
  const activeTab = availableTabs.find((t) => t.key === tab)?.key || 'overview'

  const handleCopyYaml = () => {
    if (iteration.yaml_content) navigator.clipboard.writeText(iteration.yaml_content)
  }

  const m = {
    profit_factor: iteration.profit_factor ?? breakdown.profit_factor ?? null,
    win_rate: iteration.win_rate ?? breakdown.win_rate ?? null,
    max_drawdown_pct: iteration.max_drawdown_pct ?? breakdown.max_drawdown_pct ?? null,
    total_trades: iteration.total_trades ?? breakdown.total_trades ?? null,
    net_profit: iteration.net_profit ?? breakdown.net_profit ?? breakdown.total_pnl_usd ?? null,
    avg_trade_pnl: iteration.avg_trade_pnl ?? breakdown.avg_trade_pnl ?? null,
    ret_dd_ratio: iteration.ret_dd_ratio ?? breakdown.ret_dd_ratio ?? null,
    stagnation_pct: iteration.stagnation_pct ?? breakdown.stagnation_pct ?? null,
    max_consecutive_losses: iteration.max_consecutive_losses ?? breakdown.max_consecutive_losses ?? null,
    payout_ratio: iteration.payout_ratio ?? breakdown.payout_ratio ?? null,
    avg_duration_minutes: iteration.avg_duration_minutes ?? breakdown.avg_duration_minutes ?? null,
    period_days: breakdown.period_days ?? null,
    fitness_score: iteration.fitness_score ?? breakdown.fitness_score ?? null,
    backtest_mode: breakdown.backtest_mode ?? null,
    direction: iteration.direction || breakdown.direction || '—',
  }

  return (
    <div className={screeningDetail ? 'gen-reasoning-detail' : undefined} style={S.panel}>
      <div style={S.header}>
        <div>
          <span style={S.title}>{iteration.strategy_name || '—'}</span>
          <span style={S.subtitle}>
            ITER #{iteration.iteration ?? iteration.iteration_number ?? '—'} | {m.direction} | {(m.backtest_mode || '—').toString().toUpperCase()}
          </span>
        </div>
      </div>

      <div style={S.tabs}>
        {availableTabs.map((t) => (
          <button key={t.key} style={S.tab(activeTab === t.key)} onClick={() => setTab(t.key)}>
            {t.label}
          </button>
        ))}
      </div>

      {activeTab === 'overview' && iteration.strategy_id && (iteration.outcome === 'pass' || iteration.passes_filters === 1) && (
        <CandidateDetailPanel key={iteration.strategy_id} strategyId={iteration.strategy_id} expectedRunId={iteration.run_id} showDetails={false} />
      )}

      {activeTab === 'overview' && (
        <>
          {iteration.hypothesis_card != null && (
            <div style={S.section}>
              <SectionHeader title="Hipótesis" />
              <HypothesisPanel hypothesis={iteration.hypothesis_card} />
            </div>
          )}
          {Array.isArray(iteration.critic_issues) && (
            <div style={S.section}>
              <SectionHeader title="Crítico causal (no es aprobación)" />
              {CRITIC_BINDING_LABEL[iteration.critic_yaml_binding?.status] && (
                <div style={{ fontSize: 11, color: iteration.critic_yaml_binding.status === 'verified' ? '#9ca3af' : '#f59e0b', marginBottom: 4 }}>
                  {CRITIC_BINDING_LABEL[iteration.critic_yaml_binding.status]}
                </div>
              )}
              <CriticIssuesPanel issues={iteration.critic_issues} />
            </div>
          )}
          <section className={screeningDetail ? 'gen-detail-card gen-screening-card' : undefined} aria-label="Métricas" role="region" style={S.section}>
            <SectionHeader title="Métricas" />
            {screeningDetail && <p>aprox. (Cribado). Las métricas del Cribado son aproximadas y no constituyen aprobación financiera.</p>}
            <div style={S.metricGrid}>
              <MetricCard label="Beneficio neto" value={fmtUSD(m.net_profit)} color={pnlColor(m.net_profit)} />
              <MetricCard label="Factor de beneficio" value={fmtRatio(m.profit_factor)} color={pfColor(m.profit_factor)} />
              <MetricCard label="Aciertos (%)" value={fmtPct(m.win_rate)} color={wrColor(m.win_rate)} />
              <MetricCard label="Drawdown máximo" value={m.max_drawdown_pct == null ? '—' : `${fmt(m.max_drawdown_pct, 1)}%`} color={ddColor(m.max_drawdown_pct)} />
              <MetricCard label="Operaciones" value={m.total_trades ?? '—'} color={(m.total_trades || 0) >= 30 ? '#e5e7eb' : '#fbbf24'} />
              <MetricCard label="Operación media" value={fmtUSD(m.avg_trade_pnl)} color={pnlColor(m.avg_trade_pnl)} />
              <MetricCard label="Retorno / DD" value={fmt(m.ret_dd_ratio)} color={(m.ret_dd_ratio || 0) > 0 ? '#93c5fd' : READABLE} />
              <MetricCard label="Estancamiento" value={fmtPct(m.stagnation_pct)} color={(m.stagnation_pct || 0) < 30 ? '#e5e7eb' : '#fbbf24'} />
              <MetricCard label="Ratio de pago" value={fmt(m.payout_ratio)} color="#e5e7eb" />
              <MetricCard label="Duración media" value={m.avg_duration_minutes != null ? `${fmt(m.avg_duration_minutes, 0)} min` : '—'} color="#e5e7eb" />
              <MetricCard label="Máx. pérdidas consecutivas" value={m.max_consecutive_losses ?? '—'} color={(m.max_consecutive_losses || 0) <= 5 ? '#e5e7eb' : '#fbbf24'} />
              <MetricCard label="Puntuación de fitness" value={fmt(m.fitness_score, 3)} color={fitColor(m.fitness_score)} />
            </div>
          </section>

          <section className={screeningDetail ? 'gen-detail-card' : undefined} aria-label="Curva de equity" role="region" style={S.section}>
            <SectionHeader title="Curva de equity" />
            {screeningDetail && <p>aprox. (Cribado)</p>}
            <EquityCurvePanel equityCurve={equityCurve} initialCapital={iteration.initial_capital ?? null} />
          </section>

          <section className={screeningDetail ? 'gen-detail-card' : undefined} aria-label="Motivos de salida" role="region" style={S.section}>
            <SectionHeader title="Motivos de salida" />
            {screeningDetail && <p>aprox. (Cribado)</p>}
            <ExitReasonsPanel exitReasons={exitReasons} />
          </section>

          {hasFailures && (
            <div style={S.section}>
              <SectionHeader title="Fallos" />
              {iteration.error_msg && <div style={S.errorBox}>{iteration.error_msg}</div>}
              {failures.length > 0 && (
                <div style={S.failureBox}>
                  {failures.map((f, i) => (
                    <div key={i} style={{ color: '#fcd34d', fontSize: 11, marginBottom: 2 }}>
                      {typeof f === 'string' ? f : f.message || f.check || JSON.stringify(f)}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </>
      )}

      {activeTab === 'yaml' && hasYaml && (
        <div className={screeningDetail ? 'gen-detail-card' : undefined}>
          <SectionHeader title="Estrategia YAML" />
          {onDownloadYaml && <button type="button" className="gen-results-detail" onClick={onDownloadYaml}>Descargar YAML</button>}
          <div style={S.yamlWrap}>
            <button style={S.copyBtn} onClick={handleCopyYaml}>Copiar</button>
            <pre style={S.yamlPre}>{iteration.yaml_content}</pre>
          </div>
        </div>
      )}

      {activeTab === 'failures' && hasFailures && (
        <div>
          <SectionHeader title="Fallos" />
          {iteration.error_msg && <div style={S.errorBox}>{iteration.error_msg}</div>}
          {failures.length > 0 && (
            <div style={S.failureBox}>
              {failures.map((f, i) => (
                <div key={i} style={{ color: '#fcd34d', fontSize: 11, marginBottom: 2 }}>
                  {typeof f === 'string' ? f : f.message || f.check || JSON.stringify(f)}
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {activeTab === 'reasoning' && hasReasoning && (
        <div>
          <SectionHeader title="Razonamiento" />
          <pre style={{ margin: 0, whiteSpace: 'pre-wrap', wordBreak: 'break-word', fontSize: 11, lineHeight: 1.5 }}>
            {iteration.llm_reasoning}
          </pre>
        </div>
      )}
    </div>
  )
}
