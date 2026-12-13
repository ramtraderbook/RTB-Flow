import useStore from '../hooks/useStore'
import { useTfLink, tfHighlight } from '../hooks/useTfLink'
import useSparklineStore from '../stores/sparklineStore'
import Sparkline from './Sparkline'
import { useShallow } from 'zustand/react/shallow'
import { tfColor } from '../utils/colors'
import InfoTooltip from './InfoTooltip'
import { formatNumber } from '../utils/format'
import { pickByPrefix } from '../utils/selectors'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

// Lee exclusivamente imbalance_*_{tf} (buy/sell count, percentile, stacked buy/sell
// [+zone/+count], dominant, trend, diagonal buy/sell). Prefijo 'imbalance_' cubre 100%.
const IMBALANCE_TABLE_PREFIXES = ['imbalance_']

const TOOLTIP_IMBALANCE = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      IMBALANCE — Desbalance agresivo por nivel
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Detecta zonas donde un lado del flujo golpea mucho más fuerte que el otro.
    </div>
    <div style={{ display: 'grid', gap: 5, color: 'var(--color-text)', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: '#22c55e', fontWeight: 700 }}>B Cnt</span> = imbalances de compra.</div>
      <div><span style={{ color: '#ef4444', fontWeight: 700 }}>S Cnt</span> = imbalances de venta.</div>
      <div><span style={{ color: '#f59e0b', fontWeight: 700 }}>Stacked</span> = varios imbalances alineados; señal más fuerte.</div>
      <div><span style={{ color: '#94a3b8', fontWeight: 700 }}>Dominant</span> = lado que domina la ventana.</div>
      <div><span style={{ color: '#22d3ee', fontWeight: 700 }}>Diag</span> = imbalance diagonal; agresión cruzada relevante.</div>
    </div>
  </div>
)

function dominantBadge(dominant) {
  if (dominant === 'BUY')
    return { text: 'BUY', color: '#22c55e', bg: 'rgba(34,197,94,0.12)' }
  if (dominant === 'SELL')
    return { text: 'SELL', color: '#ef4444', bg: 'rgba(239,68,68,0.12)' }
  return { text: '—', color: 'var(--color-text-muted)', bg: 'transparent' }
}

function trendBadge(trend) {
  switch (trend) {
    case 'BUY_PERSISTING':
      return { text: '▲▲ BUY', color: '#22c55e', bg: 'rgba(34,197,94,0.15)' }
    case 'SELL_PERSISTING':
      return { text: '▼▼ SELL', color: '#ef4444', bg: 'rgba(239,68,68,0.15)' }
    case 'SHIFTING_BULL':
      return { text: '↑ BULL', color: '#4ade80', bg: 'rgba(74,222,128,0.10)' }
    case 'SHIFTING_BEAR':
      return { text: '↓ BEAR', color: '#f87171', bg: 'rgba(248,113,113,0.10)' }
    default:
      return { text: '—', color: 'var(--color-text-muted)', bg: 'transparent' }
  }
}

function stackedBadge(buy, sell) {
  if (buy && sell)
    return { text: 'B+S', color: '#f59e0b', bg: 'rgba(245,158,11,0.12)' }
  if (buy)
    return { text: '▲ STK', color: '#22c55e', bg: 'rgba(34,197,94,0.12)' }
  if (sell)
    return { text: '▼ STK', color: '#ef4444', bg: 'rgba(239,68,68,0.12)' }
  return null
}

function fmtPct(val) {
  if (val == null) return '—'
  return `P${Math.round(val)}`
}

function pctColor(val) {
  if (val == null) return 'var(--color-text-muted)'
  if (val >= 90) return '#ef4444'
  if (val >= 75) return '#f59e0b'
  if (val >= 50) return '#94a3b8'
  return '#94a3b8'
}

function diagonalBadge(dBuy, dSell) {
  if (!dBuy && !dSell) return null
  if (dBuy > 0 && dSell === 0)
    return { text: `↗${dBuy}`, color: '#22c55e' }
  if (dSell > 0 && dBuy === 0)
    return { text: `↘${dSell}`, color: '#ef4444' }
  // ambos
  return { text: `↗${dBuy}/↘${dSell}`, color: '#f59e0b' }
}

export default function ImbalanceTable() {
  const of = useStore(useShallow((s) => pickByPrefix(s.indicators?.orderflow || {}, IMBALANCE_TABLE_PREFIXES)))
  const { hoveredTf, rowProps } = useTfLink()
  const buffers = useSparklineStore((s) => s.buffers)

  const anyStacked = TIMEFRAMES.some(
    (tf) => of[`imbalance_stacked_buy_${tf}`] || of[`imbalance_stacked_sell_${tf}`]
  )

  const rows = TIMEFRAMES.map((tf) => {
    const buyCnt   = of[`imbalance_buy_count_${tf}`] ?? null
    const sellCnt  = of[`imbalance_sell_count_${tf}`] ?? null
    const buyPct   = of[`imbalance_buy_percentile_${tf}`]
    const sellPct  = of[`imbalance_sell_percentile_${tf}`]
    const stkBuy   = of[`imbalance_stacked_buy_${tf}`]
    const stkSell  = of[`imbalance_stacked_sell_${tf}`]
    const dominant = of[`imbalance_dominant_${tf}`] ?? 'NEUTRAL'
    const trend    = of[`imbalance_trend_${tf}`] ?? 'NEUTRAL'
    const diagBuy  = of[`imbalance_diagonal_buy_${tf}`] ?? 0
    const diagSell = of[`imbalance_diagonal_sell_${tf}`] ?? 0
    return { tf, buyCnt, sellCnt, buyPct, sellPct, stkBuy, stkSell, dominant, trend, diagBuy, diagSell }
  })

  const hasData = rows.some((r) => r.buyCnt !== null)

  return (
    <div
      className="rounded flex flex-col h-full bg-panel-alt"
      style={{
        border: anyStacked ? '1px solid #22c55e' : '1px solid var(--color-border)',
      }}
    >
      {/* Header */}
      <div className="px-4 py-2 flex items-center justify-between flex-shrink-0 border-b border-border">
        <div className="flex items-center gap-2">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: 'var(--color-primary)' }} />
          <span className="text-sm font-semibold tracking-widest text-fg-dim">
            IMBALANCE
          </span>
          <span className="text-[10px] text-fg-dim">
            <InfoTooltip label="?" content={TOOLTIP_IMBALANCE} align="left" />
          </span>
        </div>
        {anyStacked && (
          <span
            className="text-xs font-semibold px-2 py-0.5 rounded"
            style={{ color: '#22c55e', backgroundColor: 'rgba(34,197,94,0.12)' }}
          >
            STACKED
          </span>
        )}
      </div>

      {/* Column headers */}
      <div
        className="grid px-3 py-1 font-semibold"
        style={{
          gridTemplateColumns: '38px 52px 44px 44px 48px 60px 54px 54px',
          borderBottom: '1px solid var(--color-border)',
          color: 'var(--color-text-muted)',
          fontSize: '10px',
          letterSpacing: '0.04em',
        }}
      >
        <span>TF</span>
        <span className="text-center">Trend</span>
        <span className="text-center">B Cnt</span>
        <span className="text-center">S Cnt</span>
        <span className="text-center">Stacked</span>
        <span className="text-center">Dominant</span>
        <span className="text-center">Tendencia</span>
        <span className="text-center">Diag</span>
      </div>

      {/* Rows */}
      <div className="font-mono text-xs flex-1">
        {!hasData ? (
          <div className="px-3 py-4 text-center" style={{ color: 'var(--color-text-muted)', fontSize: '11px' }}>
            Acumulando barras...
          </div>
        ) : (
          rows.map(({ tf, buyCnt, sellCnt, buyPct, sellPct, stkBuy, stkSell, dominant, trend, diagBuy, diagSell }, i) => {
            const dom = dominantBadge(dominant)
            const trnd = trendBadge(trend)
            const stk = stackedBadge(stkBuy, stkSell)
            const diag = diagonalBadge(diagBuy, diagSell)
            const rowHighlight = (stkBuy || stkSell)
              ? 'rgba(34,197,94,0.04)'
              : i % 2 === 1 ? 'var(--color-row-alt)' : 'transparent'

            return (
              <div key={tf}>
                {/* Main row */}
                <div
                  className="grid px-3 py-1 items-center"
                  {...rowProps(tf)}
                  style={{
                    gridTemplateColumns: '38px 52px 44px 44px 48px 60px 54px 54px',
                    backgroundColor: rowHighlight,
                    borderBottom: '1px solid var(--color-border-row)',
                    fontSize: '11px',
                    transition: 'background-color 0.12s ease, box-shadow 0.12s ease',
                    ...tfHighlight(tf === hoveredTf, tf),
                  }}
                >
                  {/* TF */}
                  <span style={{ color: tfColor(tf), fontWeight: 600 }}>{tf}</span>

                  {/* Sparkline: net imbalance (buy - sell) en vivo */}
                  <div className="flex items-center justify-center">
                    <Sparkline data={buffers[`imb_net_${tf}`]} width={46} />
                  </div>

                  {/* Buy count + percentile */}
                  <div className="flex flex-col items-center leading-none">
                    <span style={{ color: buyCnt == null ? 'var(--color-text-muted)' : buyCnt > 0 ? '#22c55e' : 'var(--color-neutral)', fontWeight: 600 }}>
                      {buyCnt ?? '—'}
                    </span>
                    {buyPct != null && (
                      <span style={{ color: pctColor(buyPct), fontSize: '8px' }}>
                        {fmtPct(buyPct)}
                      </span>
                    )}
                  </div>

                  {/* Sell count + percentile */}
                  <div className="flex flex-col items-center leading-none">
                    <span style={{ color: sellCnt == null ? 'var(--color-text-muted)' : sellCnt > 0 ? '#ef4444' : 'var(--color-neutral)', fontWeight: 600 }}>
                      {sellCnt ?? '—'}
                    </span>
                    {sellPct != null && (
                      <span style={{ color: pctColor(sellPct), fontSize: '8px' }}>
                        {fmtPct(sellPct)}
                      </span>
                    )}
                  </div>

                  {/* Stacked badge */}
                  <div className="flex justify-center">
                    {stk ? (
                      <span
                        style={{
                          color: stk.color,
                          backgroundColor: stk.bg,
                          borderRadius: '3px',
                          padding: '1px 5px',
                          fontSize: '9px',
                          fontWeight: 700,
                        }}
                      >
                        {stk.text}
                      </span>
                    ) : (
                      <span style={{ color: '#2d3748' }}>—</span>
                    )}
                  </div>

                  {/* Dominant */}
                  <div className="flex justify-center">
                    <span
                      style={{
                        color: dom.color,
                        backgroundColor: dom.bg,
                        borderRadius: '3px',
                        padding: '1px 5px',
                        fontSize: '9px',
                        fontWeight: 600,
                      }}
                    >
                      {dom.text}
                    </span>
                  </div>

                  {/* Trend */}
                  <div className="flex justify-center">
                    {trend !== 'NEUTRAL' ? (
                      <span
                        style={{
                          color: trnd.color,
                          backgroundColor: trnd.bg,
                          borderRadius: '3px',
                          padding: '1px 4px',
                          fontSize: '8px',
                          fontWeight: 700,
                        }}
                      >
                        {trnd.text}
                      </span>
                    ) : (
                      <span style={{ color: '#2d3748' }}>—</span>
                    )}
                  </div>

                  {/* Diagonal */}
                  <div className="flex justify-center">
                    {diag ? (
                      <span style={{ color: diag.color, fontSize: '10px', fontWeight: 600 }}>
                        {diag.text}
                      </span>
                    ) : (
                      <span style={{ color: '#2d3748' }}>—</span>
                    )}
                  </div>
                </div>

                {/* Sub-row: stacked zones cuando activo */}
                {(stkBuy || stkSell) && (() => {
                  const buyZone  = of[`imbalance_stacked_buy_zone_${tf}`]
                  const sellZone = of[`imbalance_stacked_sell_zone_${tf}`]
                  const buyCt    = of[`imbalance_stacked_buy_count_${tf}`] || 0
                  const sellCt   = of[`imbalance_stacked_sell_count_${tf}`] || 0
                  return (
                    <div
                      className="px-3 pb-1 flex items-center gap-3"
                      style={{
                        backgroundColor: rowHighlight,
                        borderBottom: '1px solid var(--color-border)',
                        fontSize: '9px',
                        color: 'var(--color-text-muted)',
                      }}
                    >
                      {stkBuy && buyZone && (
                        <span>
                          <span style={{ color: '#22c55e' }}>↑ {buyCt}×</span>{' '}
                          ${formatNumber(buyZone[0], 0)} – ${formatNumber(buyZone[1], 0)}
                        </span>
                      )}
                      {stkSell && sellZone && (
                        <span>
                          <span style={{ color: '#ef4444' }}>↓ {sellCt}×</span>{' '}
                          ${formatNumber(sellZone[0], 0)} – ${formatNumber(sellZone[1], 0)}
                        </span>
                      )}
                    </div>
                  )
                })()}
              </div>
            )
          })
        )}
      </div>
    </div>
  )
}
