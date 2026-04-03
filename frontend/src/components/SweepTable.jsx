import useStore from '../hooks/useStore'

function fmtBTC(val) {
  if (!val && val !== 0) return '—'
  const abs = Math.abs(val)
  if (abs >= 1000) return `${(val / 1000).toFixed(1)}K`
  return val.toFixed(2)
}

function fmtTime(ts) {
  if (!ts) return '—'
  return new Date(ts).toLocaleTimeString('es-ES', { hour12: false })
}

function fmtUSD(val) {
  if (!val && val !== 0) return '—'
  if (val >= 1000) return `$${(val / 1000).toFixed(1)}K`
  return `$${val.toFixed(0)}`
}

export default function SweepTable() {
  const indicators = useStore((s) => s.indicators)
  const of = indicators?.orderflow || {}

  const sweepList = of['sweep_recent_list'] || []
  const sweepCount5m = of['sweep_count_5m']
  const sweepDom5m = of['sweep_dominant_5m']

  function dirLabel(dir) {
    if (!dir) return { text: '—', color: '#475569' }
    const up = dir === 'BUY' || dir === 'UP'
    return {
      text: up ? 'COMPRA ↑' : 'VENTA ↓',
      color: up ? '#22c55e' : '#ef4444',
    }
  }

  function domText(dom) {
    if (!dom) return '—'
    if (dom === 'BUY') return 'BUY'
    if (dom === 'SELL') return 'SELL'
    return 'BALANCED'
  }

  return (
    <div className="rounded" style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b' }}>
      <div className="px-4 py-2 flex items-center gap-2 flex-shrink-0" style={{ borderBottom: '1px solid #1e293b' }}>
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#22d3ee' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">SWEEPS</span>
      </div>

      {sweepList.length === 0 ? (
        <div className="px-4 py-3 text-xs text-center" style={{ color: '#475569' }}>
          Sin sweeps recientes
        </div>
      ) : (
        <div className="font-mono text-xs">
          <div
            className="grid px-3 py-1 font-semibold"
            style={{ gridTemplateColumns: '60px 80px 70px 70px 50px', borderBottom: '1px solid #1e293b', color: '#475569' }}
          >
            <span>Hora</span>
            <span className="text-center">Dir</span>
            <span className="text-right pr-2">Vol</span>
            <span className="text-right pr-2">Rango$</span>
            <span className="text-center">Nivc</span>
          </div>

          {sweepList.map((sweep, i) => {
            const dir = dirLabel(sweep.direction || sweep.dir)
            return (
              <div
                key={i}
                className="grid px-3 py-1"
                style={{ gridTemplateColumns: '60px 80px 70px 70px 50px', borderBottom: '1px solid #0d1520' }}
              >
                <span style={{ color: '#475569' }}>{fmtTime(sweep.timestamp || sweep.ts)}</span>
                <span className="text-center" style={{ color: dir.color }}>{dir.text}</span>
                <span className="text-right pr-2" style={{ color: '#94a3b8' }}>{fmtBTC(sweep.volume || sweep.vol)}</span>
                <span className="text-right pr-2" style={{ color: '#64748b' }}>{fmtUSD(sweep.range_usd || sweep.range)}</span>
                <span className="text-center" style={{ color: '#94a3b8' }}>{sweep.levels ?? '—'}</span>
              </div>
            )
          })}
        </div>
      )}

      <div
        className="px-3 py-1 text-xs flex gap-3"
        style={{ borderTop: '1px solid #1e293b', color: '#475569' }}
      >
        <span>
          5min:{' '}
          <span style={{ color: '#94a3b8' }}>{sweepCount5m != null ? `${sweepCount5m} sweeps` : '—'}</span>
        </span>
        <span>
          Dom:{' '}
          <span style={{ color: sweepDom5m === 'BUY' ? '#22c55e' : sweepDom5m === 'SELL' ? '#ef4444' : '#94a3b8' }}>
            {domText(sweepDom5m)}
          </span>
        </span>
      </div>
    </div>
  )
}
