import InfoTooltip from '../InfoTooltip'
import type { Metrics } from './nautilusApi'
import type { ResultClass } from './nautilusDoctrine'
import { formatNumber } from '../../utils/formatNumber'

interface MetricsGridProps {
  metrics: Metrics | undefined | null
  resultClass?: ResultClass
  /** True when resultClass === 'SCREENING' — Cribado PnL is approximate by design. */
  degraded: boolean
}

type Kind = 'pnl' | 'structural'

interface TileSpec {
  key: keyof Metrics
  label: string
  help: string
  kind: Kind
  decimals?: number
  suffix?: string
  signed?: boolean
  /** Colors the value even when not "signed" (e.g. drawdown is always a loss). */
  fixedTone?: string
}

const TILES: TileSpec[] = [
  { key: 'total_pnl', label: 'PnL Net', help: 'Total net profit or loss after fees, in USDT.', kind: 'pnl', signed: true, suffix: ' USDT' },
  { key: 'total_pnl_pct', label: 'PnL %', help: 'Net profit or loss as a percentage of starting capital.', kind: 'pnl', signed: true, suffix: '%' },
  { key: 'win_rate', label: 'Win Rate', help: 'Share of trades that closed with a positive net PnL.', kind: 'pnl', decimals: 1, suffix: '%' },
  { key: 'profit_factor', label: 'Profit Factor', help: 'Gross profit divided by gross loss; above 1 means the winners outweigh the losers.', kind: 'pnl' },
  { key: 'total_trades', label: 'Total Trades', help: 'Number of closed trades in the run.', kind: 'structural', decimals: 0 },
  { key: 'max_drawdown_pct', label: 'Max Drawdown', help: 'Deepest peak-to-trough equity decline, as a percentage.', kind: 'structural', decimals: 1, suffix: '%', fixedTone: 'var(--color-negative)' },
  { key: 'sharpe_ratio', label: 'Sharpe', help: 'Risk-adjusted return using total return volatility; higher is better.', kind: 'pnl', signed: true },
  { key: 'sortino_ratio', label: 'Sortino', help: 'Risk-adjusted return that penalizes only downside volatility; higher is better.', kind: 'pnl', signed: true },
  { key: 'expectancy', label: 'Expectancy', help: 'Average net PnL you can expect per trade, in USDT.', kind: 'pnl', signed: true, suffix: ' USDT' },
  { key: 'avg_rr', label: 'Avg R:R', help: 'Average winning trade size divided by average losing trade size.', kind: 'structural' },
  { key: 'avg_win', label: 'Avg Win', help: 'Mean net PnL of the winning trades, in USDT.', kind: 'pnl', signed: true, suffix: ' USDT' },
  { key: 'avg_loss', label: 'Avg Loss', help: 'Mean net PnL of the losing trades, in USDT.', kind: 'pnl', signed: true, suffix: ' USDT' },
  { key: 'sqn', label: 'SQN', help: 'System Quality Number: expectancy scaled by trade count and volatility.', kind: 'pnl', signed: true },
  { key: 'calmar_ratio', label: 'Calmar', help: 'Return divided by max drawdown; how much return you earn per unit of worst-case pain.', kind: 'pnl', signed: true },
  { key: 'max_consecutive_wins', label: 'Max Consec. Wins', help: 'Longest streak of consecutive winning trades.', kind: 'structural', decimals: 0 },
  { key: 'max_consecutive_losses', label: 'Max Consec. Losses', help: 'Longest streak of consecutive losing trades.', kind: 'structural', decimals: 0 },
  { key: 'total_fees', label: 'Total Fees', help: 'Sum of all entry and exit fees charged over the run, in USDT.', kind: 'structural', suffix: ' USDT' },
]

function formatValue(raw: unknown, spec: TileSpec): { text: string; positive: boolean | null } {
  const n = typeof raw === 'number' ? raw : Number(raw)
  if (raw == null || Number.isNaN(n)) return { text: '—', positive: null }
  if (!Number.isFinite(n)) return { text: n > 0 ? '∞' : '-∞', positive: n > 0 }
  const positive = spec.signed ? (n > 0 ? true : n < 0 ? false : null) : null
  const prefix = spec.signed && n > 0 ? '+' : ''
  return { text: `${prefix}${formatNumber(n, spec.decimals ?? 2)}${spec.suffix ?? ''}`, positive }
}

function Tile({ spec, metrics, degraded }: { spec: TileSpec; metrics: Metrics; degraded: boolean }) {
  const suppressed = degraded && spec.kind === 'pnl'
  const { text, positive } = formatValue(metrics[spec.key], spec)

  let color: string
  if (suppressed) color = 'var(--color-neutral)'
  else if (spec.fixedTone) color = spec.fixedTone
  else if (positive === true) color = 'var(--color-positive)'
  else if (positive === false) color = 'var(--color-negative)'
  else color = 'var(--color-text)'

  return (
    <div style={{ display: 'flex', flexDirection: 'column', opacity: suppressed ? 0.5 : 1 }}>
      <span style={{ display: 'flex', alignItems: 'center', gap: 4, color: 'var(--color-text-muted)', fontSize: 10 }}>
        {spec.label}
        <InfoTooltip content={<span>{spec.help}</span>} />
      </span>
      <span style={{ color, fontWeight: 'bold', fontSize: 12 }}>{text}</span>
      {suppressed && (
        <span style={{ color: 'var(--color-text-muted)', fontSize: 9, fontStyle: 'italic' }}>not meaningful</span>
      )}
    </div>
  )
}

export default function MetricsGrid({ metrics, resultClass, degraded }: MetricsGridProps) {
  const m = metrics || {}

  return (
    <div style={{ fontFamily: 'var(--font-mono)' }}>
      {degraded && (
        <div
          style={{
            marginBottom: 8,
            padding: '5px 8px',
            borderRadius: 4,
            border: '1px solid var(--color-warning)',
            color: 'var(--color-warning)',
            fontSize: 10,
            lineHeight: 1.4,
          }}
        >
          SCREENING result — PnL, win rate and risk ratios are approximate by design (exits resolve
          at bar close, not tick by tick). Read them as "does it fire?", never rank or promote by them.
        </div>
      )}

      {m.liquidated && (
        <div
          style={{
            marginBottom: 8,
            padding: '5px 8px',
            borderRadius: 4,
            border: '1px solid var(--color-negative)',
            background: 'var(--color-negative-deep)',
            color: 'var(--color-negative-bright)',
            fontSize: 11,
            fontWeight: 'bold',
            letterSpacing: '0.06em',
          }}
        >
          LIQUIDATED — the account was wiped out during this run.
        </div>
      )}

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, 1fr)', gap: '6px 12px' }}>
        {TILES.map((spec) => (
          <Tile key={String(spec.key)} spec={spec} metrics={m} degraded={degraded} />
        ))}
      </div>
    </div>
  )
}
