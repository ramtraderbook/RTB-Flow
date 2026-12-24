import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import InfoTooltip from './InfoTooltip'
import { formatNumber } from '../utils/format'
import { INCOMPLETE_BOOK_TOOLTIP } from '../utils/obDepth'

const DEPTHS = [
  { key: '1pct', label: '1%' },
  { key: '2pct', label: '2%' },
  { key: '5pct', label: '5%' },
  { key: '10pct', label: '10%' },
]

const TOOLTIP_OB_DEPTH = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      OB DEPTH — Liquidez pasiva del book
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Compara liquidez BID vs ASK dentro de distintas profundidades alrededor del precio.
    </div>
    <div style={{ display: 'grid', gap: 5, color: 'var(--color-text-secondary)', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: '#22c55e', fontWeight: 700 }}>Bid Liq.</span> = liquidez compradora pasiva; posible soporte.</div>
      <div><span style={{ color: '#ef4444', fontWeight: 700 }}>Ask Liq.</span> = liquidez vendedora pasiva; posible resistencia.</div>
      <div><span style={{ color: '#38bdf8', fontWeight: 700 }}>Ratio &gt; 1</span> = domina BID; más soporte relativo.</div>
      <div><span style={{ color: '#ef4444', fontWeight: 700 }}>Ratio &lt; 1</span> = domina ASK; más techo relativo.</div>
      <div><span style={{ color: '#94a3b8', fontWeight: 700 }}>BAL</span> = book equilibrado; no sobreinterpretar.</div>
      <div><span style={{ color: '#f59e0b', fontWeight: 700 }}>Clave</span>: combinar con agresiones, Delta y sweeps.</div>
    </div>
  </div>
)

function fmtBTC(val) {
  if (val == null || val === '') return '—'
  const n = Number(val)
  if (isNaN(n)) return '—'
  if (Math.abs(n) >= 1000) return `${formatNumber(n / 1000, 1)}K BTC`
  return `${formatNumber(n, 2)} BTC`
}

function fmtRatio(val) {
  if (val == null || val === '') return { text: '—', color: 'var(--color-text-muted)' }
  const n = Number(val)
  if (isNaN(n)) return { text: '—', color: 'var(--color-text-muted)' }
  let color = 'var(--color-neutral)'
  if (n > 1.2) color = '#22c55e'
  else if (n < 0.8) color = '#ef4444'
  return { text: formatNumber(n, 2), color }
}

function fmtPressure(val) {
  if (!val) return { text: '—', color: 'var(--color-text-muted)' }
  if (val === 'BID_HEAVY') return { text: '🟢 BID', color: '#22c55e' }
  if (val === 'ASK_HEAVY') return { text: '🔴 ASK', color: '#ef4444' }
  return { text: '⚪ BAL', color: 'var(--color-neutral)' }
}

function fmtGlobalPressure(val) {
  if (!val) return null
  if (val === 'BID_HEAVY') return { text: 'BID HEAVY', bg: '#166534', color: '#4ade80' }
  if (val === 'ASK_HEAVY') return { text: 'ASK HEAVY', bg: '#7f1d1d', color: '#f87171' }
  return { text: 'BALANCED', bg: 'var(--color-surface-2)', color: 'var(--color-neutral)' }
}

export default function OBDepthTable() {
  const depth = useStore(useShallow((s) => s.indicators?.depth ?? {}))

  const globalPressure = fmtGlobalPressure(depth['ob_depth_pressure'])
  const globalPressureMissing =
    Object.prototype.hasOwnProperty.call(depth, 'ob_depth_pressure') &&
    depth['ob_depth_pressure'] == null

  return (
    <div className="rounded bg-panel-alt border border-border">
      {/* Header */}
      <div className="px-4 py-2 flex items-center gap-2 flex-shrink-0 border-b border-border">
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#38bdf8' }} />
        <span className="text-sm font-semibold tracking-widest text-fg-dim">OB DEPTH — LIQUIDEZ</span>
        <span className="text-[10px] text-fg-dim">
          <InfoTooltip label="?" content={TOOLTIP_OB_DEPTH} align="left" />
        </span>
        {globalPressure ? (
          <span
            className="ml-auto text-xs font-bold"
            style={{
              backgroundColor: globalPressure.bg,
              color: globalPressure.color,
              borderRadius: '4px',
              padding: '1px 6px',
            }}
          >
            {globalPressure.text}
          </span>
        ) : globalPressureMissing ? (
          <span
            className="ml-auto text-xs font-bold"
            title={INCOMPLETE_BOOK_TOOLTIP}
            style={{
              backgroundColor: 'var(--color-surface-2)',
              color: 'var(--color-text-muted)',
              borderRadius: '4px',
              padding: '1px 6px',
            }}
          >
            —
          </span>
        ) : null}
      </div>

      {/* Table */}
      <div className="font-mono text-xs">
        {/* Column headers */}
        <div
          className="grid px-3 py-1 font-semibold border-b border-border text-fg-muted"
          style={{
            gridTemplateColumns: '50px 1fr 1fr 60px 80px',
          }}
        >
          <span>Prof.</span>
          <span className="text-right pr-2">Bid Liq.</span>
          <span className="text-right pr-2">Ask Liq.</span>
          <span className="text-center">Ratio</span>
          <span className="text-center">Presión</span>
        </div>

        {DEPTHS.map(({ key, label }) => {
          const bid = depth[`ob_depth_bid_${key}`]
          const ask = depth[`ob_depth_ask_${key}`]
          const ratio = depth[`ob_depth_ratio_${key}`]
          // Per-depth pressure derived from ratio
          const depthRatio = ratio != null ? Number(ratio) : null
          let pressureVal = null
          if (depthRatio != null && !isNaN(depthRatio)) {
            if (depthRatio > 1.2) pressureVal = 'BID_HEAVY'
            else if (depthRatio < 0.8) pressureVal = 'ASK_HEAVY'
            else pressureVal = 'BALANCED'
          }

          const ratioFmt = fmtRatio(ratio)
          const pressureFmt = fmtPressure(pressureVal)

          return (
            <div
              key={key}
              className="grid px-3 py-1"
              style={{
                gridTemplateColumns: '50px 1fr 1fr 60px 80px',
                borderBottom: '1px solid var(--color-border-row)',
              }}
            >
              <span style={{ color: '#38bdf8', fontWeight: 600 }}>{label}</span>
              <span
                className="text-right pr-2"
                style={{ color: '#94a3b8' }}
                title={bid == null ? INCOMPLETE_BOOK_TOOLTIP : undefined}
              >
                {fmtBTC(bid)}
              </span>
              <span
                className="text-right pr-2"
                style={{ color: '#94a3b8' }}
                title={ask == null ? INCOMPLETE_BOOK_TOOLTIP : undefined}
              >
                {fmtBTC(ask)}
              </span>
              <span
                className="text-center font-semibold"
                style={{ color: ratioFmt.color }}
                title={ratio == null ? INCOMPLETE_BOOK_TOOLTIP : undefined}
              >
                {ratioFmt.text}
              </span>
              <span
                className="text-center"
                style={{ color: pressureFmt.color }}
                title={pressureVal == null ? INCOMPLETE_BOOK_TOOLTIP : undefined}
              >
                {pressureFmt.text}
              </span>
            </div>
          )
        })}
      </div>

      {/* Footer — spread / mid */}
      <div className="px-3 py-1 text-xs flex gap-4 border-t border-border text-fg-muted">
        <span>
          Spread:{' '}
          <span style={{ color: '#94a3b8' }}>
            {depth['dom_spread'] != null ? `$${formatNumber(depth['dom_spread'], 1)}` : '—'}
          </span>
        </span>
        <span>
          Mid:{' '}
          <span style={{ color: '#94a3b8' }}>
            {depth['dom_mid_price'] != null ? `$${formatNumber(depth['dom_mid_price'], 1)}` : '—'}
          </span>
        </span>
        <span>
          Ratio DOM:{' '}
          <span
            style={{
              color: depth['dom_ratio'] != null
                ? Number(depth['dom_ratio']) > 1.2
                  ? '#22c55e'
                  : Number(depth['dom_ratio']) < 0.8
                    ? '#ef4444'
                    : '#94a3b8'
                : 'var(--color-text-muted)',
            }}
          >
            {depth['dom_ratio'] != null ? formatNumber(depth['dom_ratio'], 2) : '—'}
          </span>
        </span>
      </div>
    </div>
  )
}
