import useStore from '../hooks/useStore'
import { tfColor } from '../utils/colors'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

function fmtBTC(val) {
  if (!val && val !== 0) return '—'
  const abs = Math.abs(val)
  if (abs >= 1000) return `${(val / 1000).toFixed(1)}K`
  return val.toFixed(2)
}

export default function LiquidationsEnhanced() {
  const indicators = useStore((s) => s.indicators)
  const of = indicators?.orderflow || {}

  const cascadeActive = of['liq_cascade_active']

  const rows = TIMEFRAMES.map((tf) => {
    const liqLong = of[`liq_long_volume_${tf}`]
    const liqShort = of[`liq_short_volume_${tf}`]
    const dominant = of[`liq_dominant_${tf}`]
    return { tf, liqLong, liqShort, dominant }
  })

  function domLabel(dom) {
    if (!dom) return { text: '—', color: '#475569' }
    if (dom === 'LONGS') return { text: 'LONGS', color: '#22c55e' }
    if (dom === 'SHORTS') return { text: 'SHORTS', color: '#ef4444' }
    return { text: dom, color: '#94a3b8' }
  }

  return (
    <div className="rounded" style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b' }}>
      <div className="px-4 py-2 flex items-center gap-2 flex-shrink-0" style={{ borderBottom: '1px solid #1e293b' }}>
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#e11d48' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">LIQUIDACIONES (OF)</span>
      </div>

      <div className="font-mono text-xs">
        <div
          className="grid px-3 py-1 font-semibold"
          style={{ gridTemplateColumns: '40px 80px 80px 70px 70px', borderBottom: '1px solid #1e293b', color: '#475569' }}
        >
          <span>TF</span>
          <span className="text-right pr-2">Liq Longs</span>
          <span className="text-right pr-2">Liq Shorts</span>
          <span className="text-center">Dominante</span>
          <span className="text-center">Cascada?</span>
        </div>

        {rows.map(({ tf, liqLong, liqShort, dominant }) => {
          const dom = domLabel(dominant)
          return (
            <div
              key={tf}
              className="grid px-3 py-1"
              style={{ gridTemplateColumns: '40px 80px 80px 70px 70px', borderBottom: '1px solid #0d1520' }}
            >
              <span style={{ color: tfColor(tf), fontWeight: 600 }}>{tf}</span>
              <span className="text-right pr-2" style={{ color: '#22c55e' }}>{fmtBTC(liqLong)}</span>
              <span className="text-right pr-2" style={{ color: '#ef4444' }}>{fmtBTC(liqShort)}</span>
              <span className="text-center" style={{ color: dom.color }}>{dom.text}</span>
              <span className="text-center" style={{ color: cascadeActive ? '#ef4444' : '#475569' }}>
                {cascadeActive ? 'SÍ 💥' : '—'}
              </span>
            </div>
          )
        })}
      </div>
    </div>
  )
}
