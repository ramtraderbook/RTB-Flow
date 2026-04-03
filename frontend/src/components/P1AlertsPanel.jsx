import useStore from '../hooks/useStore'

function relativeTime(ts) {
  const diff = Math.floor((Date.now() - ts) / 1000)
  if (diff < 60) return `hace ${diff}s`
  const mins = Math.floor(diff / 60)
  return `hace ${mins}m`
}

function alertLabel(type, data) {
  switch (type) {
    case 'orderflow_absorption': {
      const dir = data?.direction || ''
      const tf = data?.timeframe || ''
      return `ABSORCIÓN${dir ? ` ${dir}` : ''}${tf ? ` · ${tf}` : ''}`
    }
    case 'orderflow_squeeze': {
      const tf = data?.timeframe || ''
      const bars = data?.bars != null ? ` ${data.bars}b` : ''
      return `OI SQUEEZE${tf ? ` · ${tf}` : ''}${bars}`
    }
    case 'orderflow_cascade': {
      const dir = data?.direction || ''
      const vol = data?.volume != null ? ` ${data.volume.toFixed(2)} BTC` : ''
      return `CASCADA${dir ? ` ${dir}` : ''}${vol}`
    }
    case 'orderflow_sweep': {
      const dir = data?.direction || ''
      const vol = data?.volume != null ? ` ${data.volume.toFixed(2)} BTC` : ''
      return `SWEEP${dir ? ` ${dir}` : ''}${vol}`
    }
    default:
      return type.replace('orderflow_', '').toUpperCase()
  }
}

function alertIcon(type) {
  switch (type) {
    case 'orderflow_absorption': return '⚡'
    case 'orderflow_squeeze': return '🔄'
    case 'orderflow_cascade': return '💥'
    case 'orderflow_sweep': return '→'
    default: return '●'
  }
}

function alertColor(type) {
  switch (type) {
    case 'orderflow_absorption': return '#f59e0b'
    case 'orderflow_squeeze': return '#a78bfa'
    case 'orderflow_cascade': return '#ef4444'
    case 'orderflow_sweep': return '#22d3ee'
    default: return '#94a3b8'
  }
}

export default function P1AlertsPanel() {
  const alerts = useStore((s) => s.orderflowAlerts)
  const visible = alerts.slice(0, 10)
  const hasAlerts = visible.length > 0

  return (
    <div
      className="rounded"
      style={{
        backgroundColor: '#0d1117',
        border: hasAlerts ? '1px solid #f59e0b' : '1px solid #1e293b',
      }}
    >
      <div className="px-4 py-2 flex items-center gap-2 flex-shrink-0" style={{ borderBottom: '1px solid #1e293b' }}>
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#fbbf24' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">ALERTAS P1</span>
        {hasAlerts && (
          <span
            className="ml-auto text-xs font-bold"
            style={{
              backgroundColor: '#f59e0b',
              color: '#000',
              borderRadius: '9999px',
              padding: '0 6px',
            }}
          >
            {visible.length}
          </span>
        )}
      </div>

      {!hasAlerts ? (
        <div className="px-4 py-3 text-xs text-center" style={{ color: '#475569' }}>
          Sin alertas P1 activas
        </div>
      ) : (
        <div className="font-mono text-xs">
          {visible.map((alert, i) => {
            const color = alertColor(alert.type)
            const icon = alertIcon(alert.type)
            const label = alertLabel(alert.type, alert.data)
            return (
              <div
                key={i}
                className="px-3 py-1 flex items-center justify-between"
                style={{ borderBottom: '1px solid #0d1520' }}
              >
                <span style={{ color }}>
                  <span style={{ marginRight: '6px' }}>{icon}</span>
                  <span className="font-semibold">{label}</span>
                </span>
                <span style={{ color: '#475569', fontSize: '10px' }}>
                  {relativeTime(alert.timestamp)}
                </span>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
