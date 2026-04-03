import useStore from '../hooks/useStore'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

function fmtBTC(val) {
  if (!val && val !== 0) return '—'
  const abs = Math.abs(val)
  if (abs >= 1000) return `${(val / 1000).toFixed(1)}K`
  return val.toFixed(2)
}

function fmtCVD(val) {
  if (val === null || val === undefined) return '—'
  const sign = val > 0 ? '+' : ''
  return `${sign}${fmtBTC(val)}`
}

function directionLabel(dir) {
  if (!dir) return { text: '→', color: '#64748b' }
  if (dir === 'RISING') return { text: '↑ RISING', color: '#22c55e' }
  if (dir === 'FALLING') return { text: '↓ FALLING', color: '#ef4444' }
  return { text: '→ FLAT', color: '#94a3b8' }
}

function divergenceLabel(div) {
  if (!div) return { text: '—', color: '#64748b', bold: false }
  if (div === 'BULLISH') return { text: 'ALCISTA ↑', color: '#22c55e', bold: true }
  if (div === 'BEARISH') return { text: 'BAJISTA ↓', color: '#ef4444', bold: true }
  return { text: '—', color: '#64748b', bold: false }
}

export default function CVDTable() {
  const indicators = useStore((s) => s.indicators)
  const of = indicators?.orderflow || {}

  const rows = TIMEFRAMES.map((tf) => {
    const cvd = of[`cvd_${tf}`]
    const change = of[`cvd_change_${tf}`]
    const direction = of[`cvd_direction_${tf}`]
    const divergence = of[`cvd_divergence_${tf}`]
    return { tf, cvd, change, direction, divergence }
  })

  return (
    <div className="rounded" style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b' }}>
      <div className="px-4 py-2 flex items-center gap-2 flex-shrink-0" style={{ borderBottom: '1px solid #1e293b' }}>
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#14b8a6' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">CVD</span>
      </div>

      <div className="font-mono text-xs">
        <div
          className="grid px-3 py-1 font-semibold"
          style={{ gridTemplateColumns: '40px 80px 80px 90px 90px', borderBottom: '1px solid #1e293b', color: '#475569' }}
        >
          <span>TF</span>
          <span className="text-right pr-2">CVD</span>
          <span className="text-right pr-2">Cambio</span>
          <span className="text-center">Dirección</span>
          <span className="text-center">Divergencia</span>
        </div>

        {rows.map(({ tf, cvd, change, direction, divergence }) => {
          const dir = directionLabel(direction)
          const div = divergenceLabel(divergence)
          const cvdColor = cvd == null ? '#475569' : cvd > 0 ? '#22c55e' : cvd < 0 ? '#ef4444' : '#64748b'
          const changeColor = change == null ? '#475569' : change > 0 ? '#22c55e' : change < 0 ? '#ef4444' : '#64748b'
          return (
            <div
              key={tf}
              className="grid px-3 py-1"
              style={{ gridTemplateColumns: '40px 80px 80px 90px 90px', borderBottom: '1px solid #0d1520' }}
            >
              <span style={{ color: '#64748b' }}>{tf}</span>
              <span className="text-right pr-2" style={{ color: cvdColor }}>{fmtCVD(cvd)}</span>
              <span className="text-right pr-2" style={{ color: changeColor }}>{fmtCVD(change)}</span>
              <span className="text-center" style={{ color: dir.color }}>{dir.text}</span>
              <span
                className="text-center"
                style={{ color: div.color, fontWeight: div.bold ? '700' : '400' }}
              >
                {div.text}
              </span>
            </div>
          )
        })}
      </div>
    </div>
  )
}
