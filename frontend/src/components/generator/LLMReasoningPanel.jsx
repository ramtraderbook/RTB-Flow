import { useState } from 'react'
import { formatNumber } from '../../utils/format'

// ── Estilos ────────────────────────────────────────────────────────────────────

const S = {
  panel: {
    background: '#0a0e17',
    border: '1px solid #1f2937',
    borderRadius: 6,
    padding: 12,
    marginTop: 8,
    fontFamily: 'monospace',
    fontSize: 12,
    color: '#e5e7eb',
  },
  tabRow: {
    display: 'flex',
    gap: 4,
    marginBottom: 10,
  },
  tab: (active) => ({
    background: active ? '#1e293b' : 'transparent',
    color: active ? '#f9fafb' : '#6b7280',
    border: '1px solid',
    borderColor: active ? '#3b82f6' : '#374151',
    borderRadius: 4,
    padding: '4px 10px',
    fontSize: 11,
    fontFamily: 'monospace',
    cursor: 'pointer',
    transition: 'all 0.15s',
  }),
  pre: {
    whiteSpace: 'pre-wrap',
    wordBreak: 'break-word',
    maxHeight: 400,
    overflowY: 'auto',
    margin: 0,
    fontSize: 11,
    lineHeight: 1.5,
  },
  yamlPre: {
    whiteSpace: 'pre',
    overflowX: 'auto',
    maxHeight: 400,
    overflowY: 'auto',
    margin: 0,
    fontSize: 11,
    lineHeight: 1.5,
    color: '#34d399',
    background: '#000',
    padding: 10,
    borderRadius: 4,
  },
  metricsGrid: {
    display: 'grid',
    gridTemplateColumns: 'repeat(3, 1fr)',
    gap: 6,
  },
  metricChip: {
    background: '#111827',
    border: '1px solid #1f2937',
    borderRadius: 4,
    padding: '6px 8px',
    textAlign: 'center',
  },
  metricLabel: { color: '#6b7280', fontSize: 9, marginBottom: 2 },
  metricValue: (color) => ({ color: color || '#e5e7eb', fontWeight: 'bold', fontSize: 13 }),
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
}

// ── Helpers ────────────────────────────────────────────────────────────────────

const fmt = (v, d = 2) => (v == null ? '—' : formatNumber(v, d))
const fmtPct = (v) => (v == null ? '—' : `${formatNumber(v, 1)}%`)
const fmtUSD = (v) => (v == null ? '—' : `$${formatNumber(v, 2)}`)

const pfColor = (v) => (v == null ? '#6b7280' : v >= 1.5 ? '#4ade80' : v >= 1.0 ? '#fbbf24' : '#f87171')
const ddColor = (v) => {
  if (v == null) return '#6b7280'
  const abs = Math.abs(v)
  return abs < 5 ? '#4ade80' : abs < 10 ? '#fbbf24' : '#f87171'
}

// ── Component ──────────────────────────────────────────────────────────────────

export default function LLMReasoningPanel({ iteration }) {
  const [tab, setTab] = useState('reasoning')

  if (!iteration) return null

  const hasReasoning = !!iteration.llm_reasoning
  const hasYaml = !!iteration.yaml_content
  const hasMetrics = !!iteration.metrics && (
    iteration.metrics.profit_factor != null ||
    iteration.metrics.win_rate != null ||
    iteration.metrics.total_trades != null
  )
  const hasFailures = !!(
    (iteration.error_msg) ||
    (iteration.fitness_failures && iteration.fitness_failures.length > 0)
  )

  // Build available tabs
  const availableTabs = []
  if (hasReasoning) availableTabs.push({ key: 'reasoning', label: 'Reasoning' })
  if (hasYaml) availableTabs.push({ key: 'yaml', label: 'YAML' })
  if (hasMetrics) availableTabs.push({ key: 'metrics', label: 'Metricas' })
  if (hasFailures) availableTabs.push({ key: 'failures', label: 'Fallos' })

  // Default tab if current is not available
  const activeTab = availableTabs.find(t => t.key === tab) ? tab : (availableTabs[0]?.key || 'reasoning')

  const handleCopyYaml = () => {
    if (iteration.yaml_content) {
      navigator.clipboard.writeText(iteration.yaml_content)
    }
  }

  const m = iteration.metrics || {}

  return (
    <div style={S.panel}>
      {/* Tabs */}
      {availableTabs.length > 1 && (
        <div style={S.tabRow}>
          {availableTabs.map(t => (
            <button key={t.key} style={S.tab(activeTab === t.key)} onClick={() => setTab(t.key)}>
              {t.label}
            </button>
          ))}
        </div>
      )}

      {/* Tab content */}
      {activeTab === 'reasoning' && hasReasoning && (
        <pre style={S.pre}>{iteration.llm_reasoning}</pre>
      )}

      {activeTab === 'yaml' && hasYaml && (
        <div style={{ position: 'relative' }}>
          <button style={S.copyBtn} onClick={handleCopyYaml}>
            Copiar
          </button>
          <pre style={S.yamlPre}>{iteration.yaml_content}</pre>
        </div>
      )}

      {activeTab === 'metrics' && hasMetrics && (
        <div style={S.metricsGrid}>
          <div style={S.metricChip}>
            <div style={S.metricLabel}>PF</div>
            <div style={S.metricValue(pfColor(m.profit_factor))}>{fmt(m.profit_factor)}</div>
          </div>
          <div style={S.metricChip}>
            <div style={S.metricLabel}>WR%</div>
            <div style={S.metricValue(m.win_rate >= 55 ? '#4ade80' : m.win_rate >= 45 ? '#fbbf24' : '#f87171')}>
              {fmtPct(m.win_rate)}
            </div>
          </div>
          <div style={S.metricChip}>
            <div style={S.metricLabel}>MaxDD%</div>
            <div style={S.metricValue(ddColor(m.max_drawdown_pct))}>{fmt(m.max_drawdown_pct, 1)}%</div>
          </div>
          <div style={S.metricChip}>
            <div style={S.metricLabel}>TRADES</div>
            <div style={S.metricValue((m.total_trades || 0) >= 30 ? '#e5e7eb' : '#fbbf24')}>
              {m.total_trades ?? '—'}
            </div>
          </div>
          <div style={S.metricChip}>
            <div style={S.metricLabel}>PnL</div>
            <div style={S.metricValue((m.total_pnl_usd || 0) >= 0 ? '#4ade80' : '#f87171')}>
              {fmtUSD(m.total_pnl_usd)}
            </div>
          </div>
          <div style={S.metricChip}>
            <div style={S.metricLabel}>AvgPnL</div>
            <div style={S.metricValue('#e5e7eb')}>{fmtUSD(m.avg_trade_pnl)}</div>
          </div>
          <div style={S.metricChip}>
            <div style={S.metricLabel}>RET/DD</div>
            <div style={S.metricValue((m.ret_dd_ratio || 0) > 0 ? '#93c5fd' : '#6b7280')}>
              {fmt(m.ret_dd_ratio)}
            </div>
          </div>
          <div style={S.metricChip}>
            <div style={S.metricLabel}>STAG%</div>
            <div style={S.metricValue((m.stagnation_pct || 0) < 30 ? '#e5e7eb' : '#fbbf24')}>
              {fmtPct(m.stagnation_pct)}
            </div>
          </div>
          <div style={S.metricChip}>
            <div style={S.metricLabel}>MAX LOSSES</div>
            <div style={S.metricValue('#e5e7eb')}>
              {m.max_consecutive_losses ?? '—'}
            </div>
          </div>
        </div>
      )}

      {activeTab === 'failures' && hasFailures && (
        <div>
          {iteration.error_msg && (
            <div style={{
              background: '#2a0a0a',
              border: '1px solid #f87171',
              borderRadius: 4,
              padding: '8px 10px',
              color: '#fca5a5',
              fontSize: 11,
              marginBottom: 8,
              whiteSpace: 'pre-wrap',
            }}>
              {iteration.error_msg}
            </div>
          )}
          {iteration.fitness_failures && iteration.fitness_failures.length > 0 && (
            <div style={{
              background: '#2a1f0a',
              border: '1px solid #fbbf24',
              borderRadius: 4,
              padding: '8px 10px',
            }}>
              <div style={{ color: '#fbbf24', fontSize: 10, fontWeight: 'bold', marginBottom: 4 }}>
                FITNESS FAILURES
              </div>
              {iteration.fitness_failures.map((f, i) => (
                <div key={i} style={{ color: '#fcd34d', fontSize: 11, marginBottom: 2 }}>
                  {typeof f === 'string' ? f : f.message || f.check || JSON.stringify(f)}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  )
}