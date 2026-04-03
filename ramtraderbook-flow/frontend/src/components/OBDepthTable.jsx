import useStore from '../hooks/useStore'

const DEPTHS = [
  { key: '1pct', label: '1%' },
  { key: '2pct', label: '2%' },
  { key: '5pct', label: '5%' },
  { key: '10pct', label: '10%' },
]

function fmtBTC(val) {
  if (val == null || val === '') return '—'
  const n = Number(val)
  if (isNaN(n)) return '—'
  if (Math.abs(n) >= 1000) return `${(n / 1000).toFixed(1)}K BTC`
  return `${n.toFixed(2)} BTC`
}

function fmtRatio(val) {
  if (val == null || val === '') return { text: '—', color: '#475569' }
  const n = Number(val)
  if (isNaN(n)) return { text: '—', color: '#475569' }
  let color = '#64748b'
  if (n > 1.2) color = '#22c55e'
  else if (n < 0.8) color = '#ef4444'
  return { text: n.toFixed(2), color }
}

function fmtPressure(val) {
  if (!val) return { text: '—', color: '#475569' }
  if (val === 'BID_HEAVY') return { text: '🟢 BID', color: '#22c55e' }
  if (val === 'ASK_HEAVY') return { text: '🔴 ASK', color: '#ef4444' }
  return { text: '⚪ BAL', color: '#64748b' }
}

function fmtGlobalPressure(val) {
  if (!val) return null
  if (val === 'BID_HEAVY') return { text: 'BID HEAVY', bg: '#166534', color: '#4ade80' }
  if (val === 'ASK_HEAVY') return { text: 'ASK HEAVY', bg: '#7f1d1d', color: '#f87171' }
  return { text: 'BALANCED', bg: '#1e293b', color: '#94a3b8' }
}

export default function OBDepthTable() {
  const depth = useStore((s) => s.indicators?.depth ?? {})

  const globalPressure = fmtGlobalPressure(depth['ob_depth_pressure'])

  return (
    <div className="rounded" style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b' }}>
      {/* Header */}
      <div
        className="px-4 py-2 flex items-center gap-2 flex-shrink-0"
        style={{ borderBottom: '1px solid #1e293b' }}
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#38bdf8' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">OB DEPTH — LIQUIDEZ</span>
        {globalPressure && (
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
        )}
      </div>

      {/* Table */}
      <div className="font-mono text-xs">
        {/* Column headers */}
        <div
          className="grid px-3 py-1 font-semibold"
          style={{
            gridTemplateColumns: '50px 1fr 1fr 60px 80px',
            borderBottom: '1px solid #1e293b',
            color: '#475569',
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
          const pressureRaw = depth[`ob_depth_pressure`] // global pressure field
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
                borderBottom: '1px solid #0d1520',
              }}
            >
              <span style={{ color: '#38bdf8', fontWeight: 600 }}>{label}</span>
              <span className="text-right pr-2" style={{ color: '#94a3b8' }}>{fmtBTC(bid)}</span>
              <span className="text-right pr-2" style={{ color: '#94a3b8' }}>{fmtBTC(ask)}</span>
              <span
                className="text-center font-semibold"
                style={{ color: ratioFmt.color }}
              >
                {ratioFmt.text}
              </span>
              <span className="text-center" style={{ color: pressureFmt.color }}>{pressureFmt.text}</span>
            </div>
          )
        })}
      </div>

      {/* Footer — spread / mid */}
      <div
        className="px-3 py-1 text-xs flex gap-4"
        style={{ borderTop: '1px solid #1e293b', color: '#475569' }}
      >
        <span>
          Spread:{' '}
          <span style={{ color: '#94a3b8' }}>
            {depth['dom_spread'] != null ? `$${Number(depth['dom_spread']).toFixed(1)}` : '—'}
          </span>
        </span>
        <span>
          Mid:{' '}
          <span style={{ color: '#94a3b8' }}>
            {depth['dom_mid_price'] != null ? `$${Number(depth['dom_mid_price']).toLocaleString('en-US', { minimumFractionDigits: 1 })}` : '—'}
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
                : '#475569',
            }}
          >
            {depth['dom_ratio'] != null ? Number(depth['dom_ratio']).toFixed(2) : '—'}
          </span>
        </span>
      </div>
    </div>
  )
}
