import { useState } from 'react'
import LLMOutcomeBadge from './LLMOutcomeBadge'
import LLMReasoningPanel from './LLMReasoningPanel'
import LLMTranscriptViewer from './LLMTranscriptViewer'
import { formatNumber } from '../../utils/format'
import { fmtRatio, pfColor } from '../../utils/metricFormat'
import StrategyTradesPanel from './StrategyTradesPanel'
import { rejectionReason } from '../../utils/rejectionReason'

// ── Estilos ────────────────────────────────────────────────────────────────────

const S: Record<string, any> = {
  wrap: {
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: '12px 14px',
    fontFamily: 'monospace',
    fontSize: 12,
    color: '#e5e7eb',
  },
  header: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 },
  title: { fontWeight: 'bold', color: '#f9fafb', fontSize: 13 },
  count: { color: '#6b7280', fontWeight: 'normal', marginLeft: 8, fontSize: 11 },
  table: { width: '100%', borderCollapse: 'collapse', fontSize: 11 },
  th: {
    color: '#6b7280',
    padding: '4px 6px',
    textAlign: 'left',
    borderBottom: '1px solid #1f2937',
    background: '#0f172a',
    whiteSpace: 'nowrap',
    fontWeight: 'normal',
    fontSize: 10,
  },
  td: {
    padding: '4px 6px',
    borderBottom: '1px solid #0f172a',
    verticalAlign: 'middle',
    whiteSpace: 'nowrap',
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    maxWidth: 160,
  },
  tdActions: {
    padding: '4px 6px',
    borderBottom: '1px solid #0f172a',
    verticalAlign: 'middle',
    whiteSpace: 'nowrap',
  },
  rowPass: {
    background: 'rgba(34, 197, 94, 0.05)',
    cursor: 'pointer',
  },
  rowDefault: {
    cursor: 'pointer',
  },
  rowAlt: {
    background: '#0f172a',
    cursor: 'pointer',
  },
  emptyMsg: { color: '#4b5563', fontSize: 11, padding: '12px 0', textAlign: 'center' },
  dlBtn: {
    background: 'transparent',
    border: '1px solid #374151',
    borderRadius: 3,
    color: '#93c5fd',
    padding: '1px 6px',
    fontFamily: 'monospace',
    fontSize: 10,
    cursor: 'pointer',
  },
}

// ── Helpers ────────────────────────────────────────────────────────────────────

const fmt = (v: any, d = 2) => (v == null ? '—' : formatNumber(v, d))
const fmtPct = (v: any) => (v == null ? '—' : `${formatNumber(v, 1)}%`)
const fmtUSD = (v: any) => (v == null ? '—' : `$${formatNumber(v, 3)}`)
const fmtMs = (v: any) => (v == null ? '—' : `${formatNumber(v / 1000, 1)}s`)
const fmtTokens = (v: any) => (v == null ? '—' : formatNumber(v, 0))

function parseFitnessBreakdown(iter: any): Record<string, any> {
  if (!iter?.fitness_breakdown_json) return {}
  const raw = iter.fitness_breakdown_json
  // El backend puede deserializar el JSON antes de enviarlo (objeto) o dejarlo como string
  if (typeof raw === 'object' && raw !== null) return raw
  try {
    return JSON.parse(raw)
  } catch {
    return {}
  }
}

const pnlColor = (v: any) => (v == null ? '#6b7280' : v > 0 ? '#4ade80' : v < 0 ? '#f87171' : '#6b7280')
// pfColor imported from shared metricFormat (handles the ∞ sentinel).
const fitnessColor = (v: any) => (v == null ? '#6b7280' : v >= 0.6 ? '#4ade80' : v >= 0.4 ? '#fbbf24' : '#f87171')
const ddColor = (v: any) => {
  if (v == null) return '#6b7280'
  const abs = Math.abs(v)
  return abs < 5 ? '#4ade80' : abs < 10 ? '#fbbf24' : '#f87171'
}

// ── Download YAML helper ────────────────────────────────────────────────────────

function downloadYaml(iteration: any) {
  if (!iteration.yaml_content) return
  const blob = new Blob([iteration.yaml_content], { type: 'text/yaml' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${iteration.strategy_name || `iter_${iteration.iteration_number}`}.yaml`
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
}

// ── Columns ────────────────────────────────────────────────────────────────────

const COLUMNS = [
  { key: 'iteration_number', label: '#',          width: 30 },
  { key: 'outcome',          label: 'OUTCOME',    width: 95 },
  { key: 'strategy_name',    label: 'NOMBRE',     width: 160 },
  { key: 'net_profit',       label: 'P&L aprox.',    width: 80 },
  { key: 'profit_factor',    label: 'PF aprox.',         width: 50 },
  { key: 'win_rate',         label: 'WR% aprox.',        width: 50 },
  { key: 'max_drawdown_pct', label: 'DD% aprox.',        width: 50 },
  { key: 'total_trades',     label: 'TRADES aprox.',     width: 50 },
  { key: 'stagnation_pct',   label: 'STAG% aprox.',      width: 60 },
  { key: 'fitness_score',    label: 'FITNESS aprox.',    width: 60 },
  { key: 'cost_usd',         label: 'COST$',      width: 60 },
  { key: 'latency_ms',       label: 'LATENCY',    width: 60 },
  { key: 'tokens',           label: 'TOKENS',      width: 60 },
  { key: 'actions',          label: '',            width: 60 },
]

// ── Component ──────────────────────────────────────────────────────────────────

export default function LLMIterationsTable({ iterations }: { iterations?: any[] }) {
  const [order, setOrder] = useState<'asc' | 'desc'>('asc')
  const [expandedId, setExpandedId] = useState<any>(null)
  const [tradesPanel, setTradesPanel] = useState<any>(null) // { id, name }
  const [transcript, setTranscript] = useState<{ runId: string; iteration: number } | null>(null)

  if (!iterations || iterations.length === 0) {
    return (
      <div className="bg-panel llm-iterations-empty" style={S.wrap}>
        <div style={S.header}>
          <div style={S.title}>Iteraciones</div>
        </div>
        <div style={S.emptyMsg}>Sin iteraciones aun</div>
      </div>
    )
  }

  const sorted = [...iterations].sort((a, b) => ((a.iteration_number ?? a.iteration ?? 0) - (b.iteration_number ?? b.iteration ?? 0)) * (order === 'asc' ? 1 : -1))

  return (
    <div className="bg-panel" style={S.wrap}>
      <div style={S.header}>
        <div style={S.title}>
          Iteraciones
          <span style={S.count}>({sorted.length})</span>
        </div>
        <label>Orden <select value={order} onChange={event => setOrder(event.target.value as 'asc' | 'desc')}><option value="asc">Más antiguas</option><option value="desc">Más recientes</option></select></label>
      </div>

      <div style={{ overflowX: 'auto' }}>
        <table style={S.table}>
          <thead>
            <tr>
              {COLUMNS.map(col => (
                <th key={col.key} style={{ ...S.th, width: col.width }}>
                  {col.label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {sorted.map((iter, idx) => {
              const isExpanded = expandedId === iter.id
              const isPass = iter.outcome === 'pass'
              const hasParsedStrategy = !['fail_llm', 'fail_provider', 'fail_parse'].includes(iter.outcome)
              const isAlt = idx % 2 === 1
              const rowStyle = isPass
                ? S.rowPass
                : isAlt
                  ? S.rowAlt
                  : S.rowDefault

              // API returns metrics as top-level fields on the llm_iterations row
              // (profit_factor, win_rate, max_drawdown_pct, total_trades, fitness_score)
              // NOT nested under iter.metrics — read directly from iter.*
               const breakdown = parseFitnessBreakdown(iter)
               const pf  = iter.profit_factor    ?? breakdown.profit_factor ?? null
               const wr  = iter.win_rate         ?? breakdown.win_rate ?? null
               const dd  = iter.max_drawdown_pct ?? breakdown.max_drawdown_pct ?? null
               const trds = iter.total_trades    ?? breakdown.total_trades ?? null
               const netPnl = iter.net_profit    ?? breakdown.net_profit ?? null
               const stagnationPct = breakdown.stagnation_pct ?? null
               const totalTokens = (iter.tokens_in || 0) + (iter.tokens_out || 0)
               // iteration_number comes from DB column "iteration"
               const iterNum = iter.iteration_number ?? iter.iteration ?? idx + 1
               const reason = rejectionReason(iter)
               const enrichedIter = {
                 ...iter,
                 metrics: breakdown,
                 fitness_failures: iter.fitness_failures || breakdown.filter_failures || breakdown.failures || [],
                 error_msg: iter.error_msg || null,
               }

              return [
                <tr
                  key={`row-${iter.id}`}
                  style={rowStyle}
                  onClick={() => setExpandedId(isExpanded ? null : iter.id)}
                >
                  {/* # */}
                  <td style={{ ...S.td, color: '#4b5563', textAlign: 'center' }}>
                    {iterNum}
                  </td>

                  {/* OUTCOME */}
                  <td style={S.td}>
                    <LLMOutcomeBadge outcome={iter.outcome} iter={iter} />
                    {reason && (
                      <div title={reason} style={{ fontSize: 9, color: '#94a3b8', maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis' }}>
                        {reason}
                      </div>
                    )}
                    {iter.cross_run_note && (
                      <div title={iter.cross_run_note} style={{ fontSize: 9, color: '#a78bfa', maxWidth: 220, overflow: 'hidden', textOverflow: 'ellipsis' }}>
                        Misma tesis: {iter.cross_run_note}
                      </div>
                    )}
                  </td>

                  {/* NOMBRE */}
                  <td style={S.td} title={iter.strategy_name}>
                    <span style={{
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                      display: 'block',
                      maxWidth: 160,
                      color: isPass ? '#e5e7eb' : '#6b7280',
                    }}>
                      {iter.strategy_name || '—'}
                    </span>
                  </td>

                  {/* NET P&L */}
                  <td style={{ ...S.td, color: pnlColor(netPnl), fontVariantNumeric: 'tabular-nums' }}>
                    {netPnl != null ? `${netPnl >= 0 ? '+' : ''}$${formatNumber(netPnl, 2)}` : '—'}
                  </td>

                  {/* PF */}
                  <td style={{ ...S.td, color: pfColor(pf) }}>
                    {fmtRatio(pf)}
                  </td>

                  {/* WR% */}
                  <td style={{ ...S.td, color: wr >= 55 ? '#4ade80' : wr >= 45 ? '#fbbf24' : '#f87171' }}>
                    {fmtPct(wr)}
                  </td>

                  {/* DD% */}
                  <td style={{ ...S.td, color: ddColor(dd) }}>
                    {dd != null ? `${fmt(dd, 1)}%` : '—'}
                  </td>

                  {/* TRADES */}
                  <td style={{ ...S.td, color: (trds || 0) >= 30 ? '#e5e7eb' : '#fbbf24' }}>
                    {trds ?? '—'}
                  </td>

                  {/* STAG% */}
                  <td
                    style={{
                      ...S.td,
                      color: stagnationPct == null ? '#6b7280' : stagnationPct <= 30 ? '#4ade80' : stagnationPct <= 50 ? '#fbbf24' : '#f87171',
                      fontWeight: stagnationPct != null && stagnationPct > 50 ? 'bold' : 'normal',
                    }}
                    title={stagnationPct != null ? `Estancamiento: ${fmtPct(stagnationPct)}` : 'Sin dato de estancamiento'}
                  >
                    {fmtPct(stagnationPct)}
                  </td>

                  {/* FITNESS */}
                  <td style={{ ...S.td, color: fitnessColor(iter.fitness_score), fontWeight: 'bold' }}>
                    {fmt(iter.fitness_score, 3)}
                  </td>

                  {/* COST$ */}
                  <td style={{ ...S.td, color: '#fbbf24' }}>
                    {fmtUSD(iter.cost_usd)}
                  </td>

                  {/* LATENCY */}
                  <td style={{ ...S.td, color: '#93c5fd' }}>
                    {fmtMs(iter.latency_ms)}
                  </td>

                  {/* TOKENS */}
                  <td style={{ ...S.td, color: '#6b7280' }}>
                    {totalTokens > 0 ? fmtTokens(totalTokens) : '—'}
                  </td>

                   {/* Actions */}
                   <td style={S.tdActions} onClick={(e) => e.stopPropagation()}>
                     {iter.run_id && <button style={S.dlBtn} onClick={() => setTranscript({ runId: iter.run_id, iteration: iterNum })}>Ver conversación</button>}
                     {hasParsedStrategy && iter.yaml_content && (
                       <button style={S.dlBtn} onClick={() => downloadYaml(iter)} title="Descargar YAML">
                         YAML
                       </button>
                     )}
                     {hasParsedStrategy && iter.strategy_id && (iter.total_trades ?? 0) > 0 && (
                       <button
                         style={{ ...S.dlBtn, color: '#a78bfa', marginLeft: 3 }}
                         onClick={() => setTradesPanel({ id: iter.strategy_id, name: iter.strategy_name })}
                         title="Ver operaciones cerradas"
                       >
                         Trades
                       </button>
                     )}
                   </td>
                </tr>,

                // Expanded row
                isExpanded && (
                  <tr key={`exp-${iter.id}`}>
                    <td colSpan={COLUMNS.length} style={{ padding: '4px 0 8px 0', border: 'none' }}>
                      <LLMReasoningPanel iteration={enrichedIter} />
                    </td>
                  </tr>
                ),
              ]
            })}
          </tbody>
        </table>
      </div>

      {transcript && <LLMTranscriptViewer runId={transcript.runId} iteration={transcript.iteration} onClose={() => setTranscript(null)} />}

      {/* Modal: Operaciones cerradas por estrategia */}
      {tradesPanel && (
        <div
          style={{
            position: 'fixed',
            inset: 0,
            zIndex: 100,
            background: 'rgba(0,0,0,0.75)',
            display: 'flex',
            alignItems: 'flex-start',
            justifyContent: 'center',
            padding: '24px 16px',
            overflowY: 'auto',
          }}
          onClick={(e) => { if (e.target === e.currentTarget) setTradesPanel(null) }}
        >
          <div style={{ width: '100%', maxWidth: 1100 }}>
            <StrategyTradesPanel
              strategyId={tradesPanel.id}
              strategyName={tradesPanel.name}
              onClose={() => setTradesPanel(null)}
            />
          </div>
        </div>
      )}
    </div>
  )
}
