import useStore from '../hooks/useStore'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

function fmtBTC(val) {
  if (!val && val !== 0) return '—'
  const abs = Math.abs(val)
  if (abs >= 1000) return `${(val / 1000).toFixed(1)}K`
  return val.toFixed(2)
}

function fmtDelta(val) {
  if (val === null || val === undefined) return '—'
  const sign = val > 0 ? '+' : ''
  return `${sign}${fmtBTC(val)}`
}

function fmtPct(val) {
  if (val === null || val === undefined) return '—'
  return `${val.toFixed(1)}%`
}

function deltaColor(val) {
  if (val === null || val === undefined) return '#475569'
  if (val > 0.01) return '#22c55e'
  if (val < -0.01) return '#ef4444'
  return '#64748b'
}

export default function DeltaEnhancedTable() {
  const indicators = useStore((s) => s.indicators)
  const of = indicators?.orderflow || {}

  const rows = TIMEFRAMES.map((tf) => {
    const delta = of[`delta_${tf}`]
    const session = of[`delta_session_${tf}`]
    const accum24 = of[`delta_accum_24bars_${tf}`]
    const fuerza = of[`delta_strength_pct_${tf}`]
    const dominance = of[`delta_dominance_${tf}`]
    return { tf, delta, session, accum24, fuerza, dominance }
  })

  function domLabel(dom) {
    if (!dom) return { text: '—', color: '#64748b' }
    if (dom === 'BUYERS') return { text: 'BUYERS', color: '#22c55e' }
    if (dom === 'SELLERS') return { text: 'SELLERS', color: '#ef4444' }
    return { text: 'NEUTRAL', color: '#94a3b8' }
  }

  return (
    <div className="rounded" style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b' }}>
      <div className="px-4 py-2 flex items-center gap-2 flex-shrink-0" style={{ borderBottom: '1px solid #1e293b' }}>
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#6366f1' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">DELTA ORDER FLOW</span>
      </div>

      <div className="font-mono text-xs">
        <div
          className="grid px-3 py-1 font-semibold"
          style={{ gridTemplateColumns: '40px 70px 80px 90px 60px 80px', borderBottom: '1px solid #1e293b', color: '#475569' }}
        >
          <span>TF</span>
          <span className="text-right pr-2">Delta</span>
          <span className="text-right pr-2">Acum Ses.</span>
          <span className="text-right pr-2">Acum 24B</span>
          <span className="text-right pr-2">Fuerza%</span>
          <span className="text-center">Dominancia</span>
        </div>

        {rows.map(({ tf, delta, session, accum24, fuerza, dominance }) => {
          const dom = domLabel(dominance)
          return (
            <div
              key={tf}
              className="grid px-3 py-1"
              style={{ gridTemplateColumns: '40px 70px 80px 90px 60px 80px', borderBottom: '1px solid #0d1520' }}
            >
              <span style={{ color: '#64748b' }}>{tf}</span>
              <span className="text-right pr-2" style={{ color: deltaColor(delta) }}>{fmtDelta(delta)}</span>
              <span className="text-right pr-2" style={{ color: deltaColor(session) }}>{fmtDelta(session)}</span>
              <span
                className="text-right pr-2 font-semibold"
                style={{ color: deltaColor(accum24) }}
              >
                {fmtDelta(accum24)}
              </span>
              <span className="text-right pr-2" style={{ color: '#94a3b8' }}>{fmtPct(fuerza)}</span>
              <span className="text-center" style={{ color: dom.color, fontSize: '10px' }}>{dom.text}</span>
            </div>
          )
        })}
      </div>
    </div>
  )
}
