import { useState } from 'react'
import CandidateDetailPanel from './CandidateDetailPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'
import { formatNumber } from '../../utils/format'
import { fmtRatio, pfColor } from '../../utils/metricFormat'

// ── Estilos ────────────────────────────────────────────────────────────────────

const S: Record<string, any> = {
  wrap: {
    display: 'flex',
    flexWrap: 'wrap',
    gap: 8,
  },
  card: {
    background: '#111827',
    border: '1px solid #1f2937',
    borderRadius: 6,
    padding: '10px 12px',
    cursor: 'pointer',
    minWidth: 160,
    flex: '1 1 160px',
    maxWidth: 220,
    transition: 'border-color 0.15s, background 0.15s',
  },
  cardHover: {
    borderColor: '#3b82f6',
    background: '#162035',
  },
  rank: (color) => ({
    fontSize: 10,
    fontWeight: 'bold',
    color,
    marginBottom: 4,
    letterSpacing: '0.06em',
  }),
  name: {
    fontSize: 11,
    color: '#e5e7eb',
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap',
    maxWidth: '100%',
    marginBottom: 6,
  },
  fitness: (color) => ({
    fontSize: 22,
    fontWeight: 'bold',
    color,
    lineHeight: 1,
    marginBottom: 6,
  }),
  metricsRow: {
    display: 'flex',
    gap: 6,
    fontSize: 10,
  },
  metricItem: {
    display: 'flex',
    flexDirection: 'column',
    alignItems: 'center',
  },
  metricLabel: { color: '#6b7280', fontSize: 9 },
  metricVal: (color) => ({ color, fontWeight: 'bold', fontSize: 11 }),
  emptyMsg: {
    color: '#4b5563',
    fontSize: 11,
    padding: '12px 0',
    textAlign: 'center',
    width: '100%',
  },
}

const RANK_COLORS = ['#fbbf24', '#9ca3af', '#f97316']

const fmt = (v, d = 2) => (v == null ? '—' : formatNumber(v, d))
const fmtPct = (v) => (v == null ? '—' : `${formatNumber(v, 1)}%`)
const fitnessColor = (v) => (v == null ? '#6b7280' : v >= 0.6 ? '#4ade80' : v >= 0.4 ? '#fbbf24' : '#f87171')
// pfColor imported from shared metricFormat (handles the ∞ sentinel).

// ── Component ──────────────────────────────────────────────────────────────────

export default function LLMTopPanel({ topResults, onSelectIteration }: { topResults?: any[]; onSelectIteration?: any }) {
  const [selected, setSelected] = useState<number | string | null>(null)
  const isMilestone = useGeneratorStore((s) => s.runType === 'milestone')
  if (!topResults || topResults.length === 0) {
    return (
      <div style={S.wrap}>
        <div style={S.emptyMsg}>Sin iteraciones aprobadas aun.</div>
      </div>
    )
  }

  return (
    <div style={S.wrap}>
      {topResults.map((iter, idx) => {
        const rankColor = RANK_COLORS[idx] || '#6b7280'
        const m = iter.metrics || {}
        const isHover = false
        const cardStyle = {
          ...S.card,
          ...(isHover ? S.cardHover : {}),
        }

        return (
          <div
            key={iter.id || idx}
            style={cardStyle}
            onMouseEnter={(e) => {
              e.currentTarget.style.borderColor = '#3b82f6'
              e.currentTarget.style.background = '#162035'
            }}
            onMouseLeave={(e) => {
              e.currentTarget.style.borderColor = '#1f2937'
              e.currentTarget.style.background = '#111827'
            }}
          >
            <button type="button" onClick={() => {
              if (isMilestone && iter.strategy_id != null) setSelected((previous) => previous === iter.strategy_id ? null : iter.strategy_id)
              else onSelectIteration?.(iter)
            }} aria-expanded={iter.strategy_id != null && selected === iter.strategy_id}>
              Detalle {iter.strategy_name || 'candidata'}
            </button>
            <div style={S.rank(rankColor)}>#{idx + 1}</div>
            <div style={S.name} title={iter.strategy_name}>
              {iter.strategy_name || '—'}
            </div>
            <div style={S.fitness(fitnessColor(iter.fitness_score))}>
              {fmt(iter.fitness_score, 3)}
            </div>
            <div style={S.metricsRow}>
              <div style={S.metricItem}>
                <div style={S.metricLabel}>PF</div>
                <div style={S.metricVal(pfColor(m.profit_factor))}>{fmtRatio(m.profit_factor)}</div>
              </div>
              <div style={S.metricItem}>
                <div style={S.metricLabel}>WR</div>
                <div style={S.metricVal(m.win_rate >= 55 ? '#4ade80' : m.win_rate >= 45 ? '#fbbf24' : '#f87171')}>
                  {fmtPct(m.win_rate)}
                </div>
              </div>
              <div style={S.metricItem}>
                <div style={S.metricLabel}>DD</div>
                <div style={S.metricVal('#f87171')}>{fmt(m.max_drawdown_pct, 1)}%</div>
              </div>
            </div>
            {isMilestone && iter.strategy_id != null && selected === iter.strategy_id && <CandidateDetailPanel key={String(iter.strategy_id)} strategyId={iter.strategy_id} />}
          </div>
        )
      })}
    </div>
  )
}