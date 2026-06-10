import useStore from '../hooks/useStore'
import { formatNumber } from '../utils/format'

function fmtTime(ts) {
  if (!ts) return '—'
  return new Date(ts).toLocaleTimeString('es-ES', { hour12: false })
}

function fmtUSD(val) {
  if (val == null) return null
  const n = Number(val)
  if (isNaN(n)) return null
  if (n >= 1000) return `$${formatNumber(n / 1000, 1)}K`
  return `$${formatNumber(n, 0)}`
}

function fmtBTC(val) {
  if (val == null) return null
  const n = Number(val)
  if (isNaN(n) || n === 0) return null
  if (Math.abs(n) >= 1000) return `${formatNumber(n / 1000, 1)}K BTC`
  return `${formatNumber(n, 2)} BTC`
}

// ── Alert renderers ───────────────────────────────────────────────────────────

function alertIcon(alertType) {
  switch (alertType) {
    case 'SPOOFING_DETECTED': return '🎭'
    case 'LAYERING_DYNAMIC': return '🧱'
    case 'FLIPPING': return '🔄'
    case 'SAT_ON_BID': return '🪑'
    case 'SAT_ON_OFFER': return '🪑'
    case 'CHANNELING_ACTIVE': return '📊'
    default: return '●'
  }
}

function alertColor(alertType) {
  switch (alertType) {
    case 'SPOOFING_DETECTED': return '#eab308'       // amarillo
    case 'LAYERING_DYNAMIC': return '#f97316'        // naranja
    case 'FLIPPING': return '#22d3ee'                // cyan
    case 'SAT_ON_BID': return '#22c55e'              // verde
    case 'SAT_ON_OFFER': return '#ef4444'            // rojo
    case 'CHANNELING_ACTIVE': return '#93c5fd'       // gris-azul
    default: return '#94a3b8'
  }
}

function alertDescription(alertType, data) {
  if (!data) return alertType

  switch (alertType) {
    case 'SPOOFING_DETECTED': {
      const dir = data.direction || data.spoofing_direction || ''
      const price = data.price ? ` @ ${fmtUSD(data.price)}` : ''
      const vol = data.volume ? ` (${fmtBTC(data.volume)})` : ''
      const count = data.count ? ` ×${data.count}` : ''
      return `SPOOFING${dir ? ` ${dir.toUpperCase()}` : ''}${price}${vol}${count}`
    }
    case 'LAYERING_DYNAMIC': {
      const dir = data.direction || data.layering_dynamic_direction || ''
      const side = data.side || ''
      const sideStr = side ? ` ${side.toLowerCase()}s` : ''
      const dirStr = dir ? ` → ${dir === 'DOWN' ? 'DRIVING DOWN' : dir === 'UP' ? 'DRIVING UP' : dir}` : ''
      return `LAYERING${sideStr}${dirStr}`
    }
    case 'FLIPPING': {
      const dir = data.direction || data.flipping_direction || ''
      const price = data.price ? ` @ ${fmtUSD(data.price)}` : ''
      const target = dir === 'SUPPORT' ? 'a soporte' : dir === 'RESISTANCE' ? 'a resistencia' : dir.toLowerCase()
      return `FLIP ${target}${price}`
    }
    case 'SAT_ON_BID': {
      const price = data.price ? ` @ ${fmtUSD(data.price)}` : ''
      const vol = data.absorbed_volume != null ? ` (absorbió ${fmtBTC(data.absorbed_volume)})` : ''
      return `SAT ON BID${price}${vol}`
    }
    case 'SAT_ON_OFFER': {
      const price = data.price ? ` @ ${fmtUSD(data.price)}` : ''
      const vol = data.absorbed_volume != null ? ` (absorbió ${fmtBTC(data.absorbed_volume)})` : ''
      return `SAT ON OFFER${price}${vol}`
    }
    case 'CHANNELING_ACTIVE': {
      const low = data.channeling_low != null ? fmtUSD(data.channeling_low) : '?'
      const high = data.channeling_high != null ? fmtUSD(data.channeling_high) : '?'
      const range = data.channeling_range != null ? ` (rango ${fmtUSD(data.channeling_range)})` : ''
      return `CHANNELING ${low} - ${high}${range}`
    }
    default:
      return alertType.replace(/_/g, ' ')
  }
}

// ── Component ─────────────────────────────────────────────────────────────────

export default function DepthAlertsPanel() {
  const depthAlerts = useStore((s) => s.depthAlerts ?? [])
  const visible = depthAlerts.slice(0, 10)
  const hasAlerts = visible.length > 0

  return (
    <div
      className="rounded"
      style={{
        backgroundColor: '#0d1117',
        border: hasAlerts ? '1px solid #9333ea' : '1px solid #1e293b',
      }}
    >
      {/* Header */}
      <div
        className="px-4 py-2 flex items-center gap-2 flex-shrink-0"
        style={{ borderBottom: '1px solid #1e293b' }}
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#c084fc' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">DEPTH ALERTS — BOOK MANIPULATION</span>
        {hasAlerts && (
          <span
            className="ml-auto text-xs font-bold"
            style={{
              backgroundColor: '#9333ea',
              color: '#fff',
              borderRadius: '9999px',
              padding: '0 6px',
            }}
          >
            {visible.length}
          </span>
        )}
      </div>

      {!hasAlerts ? (
        <div className="px-4 py-3 text-xs text-center font-mono" style={{ color: '#475569' }}>
          Sin alertas de profundidad
        </div>
      ) : (
        <div className="font-mono text-xs">
          {visible.map((alert, i) => {
            const alertType = alert.type || ''
            const color = alertColor(alertType)
            const icon = alertIcon(alertType)
            const desc = alertDescription(alertType, alert.data)
            const time = fmtTime(alert.timestamp)

            return (
              <div
                key={i}
                className="px-3 py-1 flex items-center gap-2"
                style={{
                  borderBottom: '1px solid #0d1520',
                  backgroundColor: i === 0 ? `${color}0d` : 'transparent',
                }}
              >
                <span style={{ color: '#475569', fontSize: '10px', flexShrink: 0 }}>
                  [{time}]
                </span>
                <span
                  style={{
                    color,
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                    flex: 1,
                  }}
                >
                  <span style={{ marginRight: '4px' }}>{icon}</span>
                  <span className="font-semibold">{desc}</span>
                </span>
              </div>
            )
          })}
        </div>
      )}
    </div>
  )
}
