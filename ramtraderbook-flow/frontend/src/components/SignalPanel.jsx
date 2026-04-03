import useStore from '../hooks/useStore'

const MODE_EMOJI = {
  TRENDING_BULLISH: '📈',
  TRENDING_BEARISH: '📉',
  RANGE: '↔️',
  TRANSITION: '🔄',
}
const MODE_COLOR = {
  TRENDING_BULLISH: '#22c55e',
  TRENDING_BEARISH: '#ef4444',
  RANGE: '#f59e0b',
  TRANSITION: '#a855f7',
}
const CONV_COLOR = (cv) => {
  if (cv >= 4) return '#22c55e'
  if (cv >= 3) return '#f59e0b'
  return '#6b7280'
}

export default function SignalPanel() {
  const engine = useStore((s) => s.signalEngine)
  const lastSignal = useStore((s) => s.lastSignal)

  const mode = engine?.market_mode || 'RANGE'
  const modeEmoji = MODE_EMOJI[mode] || '↔️'
  const modeColor = MODE_COLOR[mode] || '#f59e0b'

  const formatTime = (ts) => {
    if (!ts) return '—'
    const diff = Date.now() - (ts > 1e12 ? ts : ts * 1000)
    const mins = Math.floor(diff / 60000)
    if (mins < 1) return 'ahora'
    if (mins < 60) return `hace ${mins}m`
    return `hace ${Math.floor(mins / 60)}h`
  }

  const formatPrice = (p) =>
    p ? `$${Number(p).toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 0 })}` : '—'

  const signalColor = (type) => {
    if (type === 'LONG') return '#22c55e'
    if (type === 'SHORT') return '#ef4444'
    if (type === 'CLOSE_LONG' || type === 'CLOSE_SHORT') return '#f59e0b'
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
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10 }}>
        <span style={{ fontWeight: 'bold', color: '#f9fafb', fontSize: 13 }}>
          🎯 MOTOR DE SEÑALES
        </span>
        <span style={{
          background: '#1f2937',
          borderRadius: 4,
          padding: '2px 8px',
          color: modeColor,
          fontWeight: 'bold',
        }}>
          {modeEmoji} {mode.replace('_', ' ')}
        </span>
      </div>

      {/* Última señal */}
      {lastSignal ? (
        <div style={{
          background: '#0f172a',
          borderRadius: 6,
          padding: '8px 12px',
          marginBottom: 10,
          borderLeft: `3px solid ${signalColor(lastSignal.type)}`,
        }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 4 }}>
            <span style={{ color: signalColor(lastSignal.type), fontWeight: 'bold' }}>
              {lastSignal.type} @ {formatPrice(lastSignal.price)}
            </span>
            <span style={{ color: CONV_COLOR(lastSignal.convergence_score), fontWeight: 'bold' }}>
              CV: {lastSignal.convergence_score}/5
            </span>
          </div>
          <div style={{ color: '#9ca3af', marginBottom: 4 }}>
            {lastSignal.strategy_name} · {formatTime(lastSignal.timestamp)}
          </div>
          {lastSignal.stop_loss && (
            <div style={{ display: 'flex', gap: 12 }}>
              <span style={{ color: '#ef4444' }}>SL: {formatPrice(lastSignal.stop_loss)}</span>
              {lastSignal.take_profit && (
                <span style={{ color: '#22c55e' }}>TP: {formatPrice(lastSignal.take_profit)}</span>
              )}
              {lastSignal.risk_reward && (
                <span style={{ color: '#f59e0b' }}>R:R {lastSignal.risk_reward.toFixed(1)}:1</span>
              )}
              {lastSignal.position_size_pct && (
                <span style={{ color: '#a855f7' }}>Size: {lastSignal.position_size_pct}%</span>
              )}
            </div>
          )}
          {lastSignal.reason && (
            <div style={{ color: '#6b7280', marginTop: 4, fontSize: 11 }}>
              {lastSignal.reason}
            </div>
          )}
        </div>
      ) : (
        <div style={{
          background: '#0f172a',
          borderRadius: 6,
          padding: '8px 12px',
          marginBottom: 10,
          color: '#6b7280',
          textAlign: 'center',
        }}>
          Sin señales activas
        </div>
      )}

      {/* Estado del motor */}
      <div style={{ display: 'flex', justifyContent: 'space-between', color: '#6b7280', fontSize: 11 }}>
        <span>Estrategias activas: <span style={{ color: '#e5e7eb' }}>{engine?.strategies_active || 0}</span></span>
        <span>
          Posición: {' '}
          <span style={{ color: engine?.position_open ? signalColor(engine.position_open) : '#6b7280' }}>
            {engine?.position_open || 'Ninguna'}
          </span>
        </span>
        <span style={{ color: '#22d3ee' }}>⚡ ACTIVO (5s)</span>
      </div>
    </div>
  )
}
