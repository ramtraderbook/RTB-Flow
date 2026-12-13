/**
 * ComparatorSummaryStrip — per-side totals (backtest / paper) + matcher counts.
 *
 * All-trades metrics (pnl_net total, win rate, trade count) are computed from
 * the FULL trade set of each side, not just matched pairs (spec REQ-003).
 */
import { useMemo, type CSSProperties } from 'react'
import { formatNumber } from '../../../utils/format'
import { formatPnl } from '../../../utils/formatNumber'

function computeSideStats(trades) {
  const count = trades.length
  if (count === 0) {
    return { count: 0, pnlNet: 0, winRate: null }
  }
  const pnlNet = trades.reduce((acc, t) => acc + (Number(t.pnl_net) || 0), 0)
  const wins = trades.filter((t) => Number(t.pnl_net) > 0).length
  const winRate = (wins / count) * 100
  return { count, pnlNet, winRate }
}

export default function ComparatorSummaryStrip({ backtestTrades = [], paperTrades = [], matchResult }) {
  const btStats = useMemo(() => computeSideStats(backtestTrades), [backtestTrades])
  const ptStats = useMemo(() => computeSideStats(paperTrades), [paperTrades])

  const matchedCount = matchResult?.matched?.length ?? 0
  const backtestOnlyCount = matchResult?.unmatchedBacktest?.length ?? 0
  const paperOnlyCount = matchResult?.unmatchedPaper?.length ?? 0

  return (
    <div style={S.strip}>
      <SideCard title="BACKTEST" stats={btStats} accent="#a855f7" />
      <SideCard title="PAPER" stats={ptStats} accent="#f97316" />
      <div style={S.matchCard}>
        <div style={S.matchLabel}>MATCHING</div>
        <div style={S.matchRow}>
          <MatchStat label="Matched" value={matchedCount} color="#22c55e" />
          <MatchStat label="Solo backtest" value={backtestOnlyCount} color="#a855f7" />
          <MatchStat label="Solo paper" value={paperOnlyCount} color="#f97316" />
        </div>
      </div>
    </div>
  )
}

function SideCard({ title, stats, accent }) {
  return (
    <div style={{ ...S.card, borderColor: `${accent}33` }}>
      <div style={{ ...S.cardTitle, color: accent }}>{title}</div>
      <div style={S.cardBody}>
        <Stat label="Trades" value={stats.count} />
        <Stat
          label="PnL neto"
          value={formatPnl(stats.pnlNet)}
          color={stats.pnlNet > 0 ? '#22c55e' : stats.pnlNet < 0 ? '#f43f5e' : '#94a3b8'}
        />
        <Stat
          label="Win rate"
          value={stats.winRate === null ? 'sin datos' : `${formatNumber(stats.winRate, 1)}%`}
        />
      </div>
    </div>
  )
}

function Stat({ label, value, color }: { label: any; value: any; color?: any }) {
  return (
    <div style={S.stat}>
      <span style={S.statLabel}>{label}</span>
      <span style={{ ...S.statValue, color: color || 'var(--color-text)' }}>{value}</span>
    </div>
  )
}

function MatchStat({ label, value, color }: { label: any; value: any; color?: any }) {
  return (
    <div style={S.matchStat}>
      <span style={{ ...S.matchValue, color }}>{value}</span>
      <span style={S.matchLabelSmall}>{label}</span>
    </div>
  )
}

const S: Record<string, CSSProperties> = {
  strip: {
    display: 'flex',
    gap: 12,
    marginBottom: 12,
    flexWrap: 'wrap',
    fontFamily: 'monospace',
  },
  card: {
    flex: '1 1 220px',
    background: 'var(--color-panel-alt)',
    border: '1px solid var(--color-border)',
    borderRadius: 6,
    padding: '10px 12px',
  },
  cardTitle: { fontSize: 11, fontWeight: 700, letterSpacing: '0.08em', marginBottom: 8 },
  cardBody: { display: 'flex', gap: 16 },
  stat: { display: 'flex', flexDirection: 'column', gap: 2 },
  statLabel: { fontSize: 9, color: 'var(--color-text-muted)', letterSpacing: '0.05em' },
  statValue: { fontSize: 14, fontWeight: 600, fontVariantNumeric: 'tabular-nums' },
  matchCard: {
    flex: '1 1 260px',
    background: 'var(--color-panel-alt)',
    border: '1px solid var(--color-border)',
    borderRadius: 6,
    padding: '10px 12px',
  },
  matchLabel: { fontSize: 11, fontWeight: 700, letterSpacing: '0.08em', color: 'var(--color-text-muted)', marginBottom: 8 },
  matchRow: { display: 'flex', gap: 16 },
  matchStat: { display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 2 },
  matchValue: { fontSize: 16, fontWeight: 700, fontVariantNumeric: 'tabular-nums' },
  matchLabelSmall: { fontSize: 9, color: 'var(--color-text-muted)' },
}
