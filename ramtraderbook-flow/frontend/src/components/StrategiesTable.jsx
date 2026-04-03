import useStore from '../hooks/useStore'

const INDICATOR_COLOR = '#6366f1'  // indigo-500

export default function StrategiesTable() {
  const engine = useStore((s) => s.signalEngine)
  const signals = useStore((s) => s.signals)

  // Agrupar señales por estrategia (última de cada una)
  const lastByStrategy = {}
  signals.forEach((sig) => {
    if (!lastByStrategy[sig.strategy_name]) {
      lastByStrategy[sig.strategy_name] = sig
    }
  })

  const strategies = [
    { name: 'Momentum_OrderFlow_Long', dir: 'LONG' },
    { name: 'Momentum_OrderFlow_Short', dir: 'SHORT' },
    { name: 'Absorption_Fade_Long', dir: 'LONG' },
    { name: 'Absorption_Fade_Short', dir: 'SHORT' },
    { name: 'Squeeze_Breakout', dir: 'LONG' },
  ]

  const formatTime = (ts) => {
    if (!ts) return '—'
    const diff = Date.now() - (ts > 1e12 ? ts : ts * 1000)
    const mins = Math.floor(diff / 60000)
    if (mins < 1) return 'ahora'
    if (mins < 60) return `${mins}m`
    return `${Math.floor(mins / 60)}h`
  }

  const dirColor = (dir) => dir === 'LONG' ? '#22c55e' : '#ef4444'

  const signalTypeColor = (type) => {
    if (type === 'LONG') return '#22c55e'
    if (type === 'SHORT') return '#ef4444'
    if (type?.startsWith('CLOSE')) return '#f59e0b'
    return '#6b7280'
  }

  return (
    <div style={{
      background: '#111827',
      border: '1px solid #1f2937',
      borderRadius: 8,
      padding: '12px 16px',
      fontFamily: 'monospace',
      fontSize: 12,
      color: '#e5e7eb',
    }}>
      {/* Header */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 10 }}>
        <div style={{
          width: 4, height: 16, background: INDICATOR_COLOR, borderRadius: 2,
        }} />
        <span style={{ fontWeight: 'bold', color: '#f9fafb', fontSize: 13 }}>
          ESTRATEGIAS
        </span>
        <span style={{
          marginLeft: 'auto',
          background: '#1f2937',
          borderRadius: 12,
          padding: '2px 8px',
          color: '#e5e7eb',
          fontSize: 11,
        }}>
          {engine?.strategies_active || 0} activas
        </span>
      </div>

      <table style={{ width: '100%', borderCollapse: 'collapse' }}>
        <thead>
          <tr style={{ borderBottom: '1px solid #374151' }}>
            {['Estrategia', 'Dir', 'Último Signal', 'Hoy'].map(h => (
              <th key={h} style={{
                textAlign: 'left', color: '#6b7280', padding: '3px 4px',
                fontSize: 11, fontWeight: 'normal',
              }}>{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {strategies.map(({ name, dir }) => {
            const last = lastByStrategy[name]
            const shortName = name
              .replace('Momentum_OrderFlow_', 'Mom. OF ')
              .replace('Absorption_Fade_', 'Abs. Fade ')
              .replace('Squeeze_Breakout', 'Squeeze Break')
            return (
              <tr key={name} style={{ borderBottom: '1px solid #1f2937' }}>
                <td style={{ padding: '5px 4px', color: '#d1d5db' }}>{shortName}</td>
                <td style={{ padding: '5px 4px', color: dirColor(dir) }}>{dir}</td>
                <td style={{ padding: '5px 4px' }}>
                  {last ? (
                    <span>
                      <span style={{ color: signalTypeColor(last.type) }}>
                        {last.type}
                      </span>
                      <span style={{ color: '#6b7280' }}> {formatTime(last.timestamp)}</span>
                    </span>
                  ) : <span style={{ color: '#4b5563' }}>—</span>}
                </td>
                <td style={{ padding: '5px 4px', color: '#9ca3af' }}>
                  {signals.filter(s => s.strategy_name === name && s.type !== 'CLOSE_LONG' && s.type !== 'CLOSE_SHORT').length}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>

      {/* Posición actual */}
      {engine?.position_open && (
        <div style={{
          marginTop: 8,
          padding: '6px 10px',
          background: '#0f172a',
          borderRadius: 6,
          borderLeft: `3px solid ${engine.position_open === 'LONG' ? '#22c55e' : '#ef4444'}`,
          color: engine.position_open === 'LONG' ? '#22c55e' : '#ef4444',
          fontWeight: 'bold',
        }}>
          Posición: {engine.position_open} · {engine.position_strategy}
        </div>
      )}
    </div>
  )
}
