import useStore from '../hooks/useStore'

const INDICATOR_COLOR = '#f59e0b'  // amber-500

export default function SignalHistoryTable() {
  const signals = useStore((s) => s.signals)

  const formatTime = (ts) => {
    if (!ts) return '—'
    const d = new Date(ts > 1e12 ? ts : ts * 1000)
    return d.toTimeString().slice(0, 8)
  }

  const formatPrice = (p) => {
    if (!p) return '—'
    return `$${Number(p).toLocaleString('en-US', { maximumFractionDigits: 0 })}`
  }

  const signalColor = (type) => {
    if (type === 'LONG') return '#22c55e'
    if (type === 'SHORT') return '#ef4444'
    if (type === 'CLOSE_LONG') return '#10b981'
    if (type === 'CLOSE_SHORT') return '#f97316'
    return '#6b7280'
  }

  const shortName = (name) => name
    .replace('Momentum_OrderFlow_', 'Mom.')
    .replace('Absorption_Fade_', 'AbsFade.')
    .replace('Squeeze_Breakout', 'Squeeze')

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
          HISTORIAL SEÑALES
        </span>
        <span style={{
          marginLeft: 'auto',
          background: '#1f2937',
          borderRadius: 12,
          padding: '2px 8px',
          color: '#e5e7eb',
          fontSize: 11,
        }}>
          {signals.length}
        </span>
      </div>

      {signals.length === 0 ? (
        <div style={{ color: '#4b5563', textAlign: 'center', padding: '16px 0' }}>
          Sin señales en esta sesión
        </div>
      ) : (
        <div style={{ maxHeight: 220, overflowY: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <thead>
              <tr style={{ borderBottom: '1px solid #374151' }}>
                {['Hora', 'Estrategia', 'Tipo', 'CV', 'Precio'].map(h => (
                  <th key={h} style={{
                    textAlign: 'left', color: '#6b7280', padding: '3px 4px',
                    fontSize: 11, fontWeight: 'normal',
                  }}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {signals.map((sig, i) => (
                <tr key={i} style={{ borderBottom: '1px solid #1f2937' }}>
                  <td style={{ padding: '4px 4px', color: '#6b7280' }}>
                    {formatTime(sig.timestamp)}
                  </td>
                  <td style={{ padding: '4px 4px', color: '#9ca3af' }}>
                    {shortName(sig.strategy_name)}
                  </td>
                  <td style={{ padding: '4px 4px', color: signalColor(sig.type), fontWeight: 'bold' }}>
                    {sig.type}
                  </td>
                  <td style={{
                    padding: '4px 4px',
                    color: sig.convergence_score >= 4 ? '#22c55e' : '#9ca3af',
                  }}>
                    {sig.convergence_score > 0 ? `${sig.convergence_score}/5` : '—'}
                  </td>
                  <td style={{ padding: '4px 4px', color: '#d1d5db' }}>
                    {formatPrice(sig.price)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
