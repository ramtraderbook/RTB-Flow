import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { formatNumber } from '../utils/format'

function fmtBTC(val) {
  if (val == null) return null
  const n = Number(val)
  if (isNaN(n) || n === 0) return null
  if (Math.abs(n) >= 1000) return `${formatNumber(n / 1000, 1)}K BTC`
  return `${formatNumber(n, 2)} BTC`
}

function fmtUSD(val) {
  if (val == null) return null
  const n = Number(val)
  if (isNaN(n) || n === 0) return null
  if (n >= 1000) return `$${formatNumber(n / 1000, 1)}K`
  return `$${formatNumber(n, 0)}`
}

function dirColor(dir) {
  if (!dir) return '#475569'
  const d = dir.toString().toUpperCase()
  if (d === 'BID' || d === 'BUY' || d === 'BULLISH' || d === 'UP') return '#22c55e'
  if (d === 'ASK' || d === 'SELL' || d === 'BEARISH' || d === 'DOWN') return '#ef4444'
  return '#eab308'
}

// ── Row builders ─────────────────────────────────────────────────────────────

function buildPulling(d) {
  const bidVol = Number(d['pulling_bid_volume_5m'] ?? 0)
  const askVol = Number(d['pulling_ask_volume_5m'] ?? 0)
  const dominant = d['pulling_dominant'] || d['pulling_direction_signal']
  const nearPrice = d['pulling_near_price']

  if (bidVol === 0 && askVol === 0) return { status: '—', dir: '—', dirColor: '#475569' }

  const near = nearPrice ? ` @ ${fmtUSD(nearPrice)}` : ''
  if (dominant === 'BID' || bidVol > askVol) {
    const vol = fmtBTC(bidVol)
    return {
      status: `BID pulling${vol ? ` ${vol}` : ''}${near}`,
      dir: '🔴 Bearish',
      dirColor: '#ef4444',
    }
  }
  const vol = fmtBTC(askVol)
  return {
    status: `ASK pulling${vol ? ` ${vol}` : ''}${near}`,
    dir: '🟢 Bullish',
    dirColor: '#22c55e',
  }
}

function buildStacking(d) {
  const bidVol = Number(d['stacking_bid_volume_5m'] ?? 0)
  const askVol = Number(d['stacking_ask_volume_5m'] ?? 0)
  const signal = d['stacking_direction_signal']
  const near = d['stacking_near_price']

  if (bidVol === 0 && askVol === 0) return { status: '—', dir: '—', dirColor: '#475569' }

  const nearStr = near ? ` @ ${fmtUSD(near)}` : ''
  if (signal === 'BID' || bidVol > askVol) {
    const vol = fmtBTC(bidVol)
    return {
      status: `BID stacking${vol ? ` ${vol}` : ''}${nearStr}`,
      dir: '🟢 Bullish',
      dirColor: '#22c55e',
    }
  }
  const vol = fmtBTC(askVol)
  return {
    status: `ASK stacking${vol ? ` ${vol}` : ''}${nearStr}`,
    dir: '🔴 Bearish',
    dirColor: '#ef4444',
  }
}

function buildWalls(d) {
  const bidCount = Number(d['bid_wall_count'] ?? 0)
  const askCount = Number(d['ask_wall_count'] ?? 0)
  const dominant = d['wall_dominant']
  const nearBid = d['nearest_bid_wall']
  const nearAsk = d['nearest_ask_wall']

  if (bidCount === 0 && askCount === 0) return { status: '—', dir: '—', dirColor: '#475569' }

  let nearStr = ''
  if (nearBid) nearStr += ` bid@${fmtUSD(nearBid)}`
  if (nearAsk) nearStr += ` ask@${fmtUSD(nearAsk)}`

  const status = `${bidCount} bid, ${askCount} ask${nearStr}`
  if (dominant === 'BID') return { status, dir: '🟢 BID', dirColor: '#22c55e' }
  if (dominant === 'ASK') return { status, dir: '🔴 ASK', dirColor: '#ef4444' }
  return { status, dir: '⚪ Neutral', dirColor: '#64748b' }
}

function buildLTHT(d) {
  const bidLevels = d['ltht_bid_levels']
  const askLevels = d['ltht_ask_levels']
  const bidLen = Array.isArray(bidLevels) ? bidLevels.length : 0
  const askLen = Array.isArray(askLevels) ? askLevels.length : 0

  if (bidLen === 0 && askLen === 0) return { status: '—', dir: '—', dirColor: '#475569' }

  const parts = []
  if (bidLen > 0) {
    const price = bidLevels[0]?.price
    parts.push(`${bidLen} bid LTHT${price ? ` @ ${fmtUSD(price)}` : ''}`)
  }
  if (askLen > 0) {
    const price = askLevels[0]?.price
    parts.push(`${askLen} ask LTHT${price ? ` @ ${fmtUSD(price)}` : ''}`)
  }

  const dir = bidLen > askLen ? '🟢 Soporte' : '🔴 Resistencia'
  const dc = bidLen > askLen ? '#22c55e' : '#ef4444'
  return { status: parts.join(', '), dir, dirColor: dc }
}

function buildSpoofing(d) {
  const detected = d['spoofing_detected']
  const count = Number(d['spoofing_count_5m'] ?? 0)
  const dir = d['spoofing_direction']

  if (!detected && count === 0) return { status: '—', dir: '—', dirColor: '#475569' }

  const dirStr = dir ? ` (${dir.toLowerCase()})` : ''
  const status = `${count} detectado${count !== 1 ? 's' : ''}${dirStr}`

  // If spoofing is on ask side → price likely to go up (bullish)
  if (dir === 'ASK') return { status, dir: '🟢 Bullish', dirColor: '#22c55e' }
  if (dir === 'BID') return { status, dir: '🔴 Bearish', dirColor: '#ef4444' }
  return { status, dir: '🟡 Precaución', dirColor: '#eab308' }
}

function buildLayering(d) {
  const signal = d['layering_signal']
  const staticBid = d['layering_static_bid']
  const staticAsk = d['layering_static_ask']
  const dynamicActive = d['layering_dynamic_active']
  const dynamicDir = d['layering_dynamic_direction']

  if (!signal && !staticBid && !staticAsk && !dynamicActive) return { status: '—', dir: '—', dirColor: '#475569' }

  let status = signal || ''
  if (!status) {
    if (dynamicActive) status = `Dinámico ${dynamicDir ? dynamicDir.toLowerCase() : ''}`
    else if (staticBid) status = 'Estático en bids'
    else if (staticAsk) status = 'Estático en asks'
  }

  return { status: status || 'Activo', dir: '🟡 Precaución', dirColor: '#eab308' }
}

function buildFlipping(d) {
  const detected = d['flipping_detected']
  const count = Number(d['flipping_count_30m'] ?? 0)
  const dir = d['flipping_direction']

  if (!detected && count === 0) return { status: '—', dir: '—', dirColor: '#475569' }

  const dirStr = dir ? ` a ${dir.toLowerCase()}` : ''
  const status = `Flip${dirStr} (${count} en 30m)`

  if (dir === 'SUPPORT') return { status, dir: '🟢 Bullish', dirColor: '#22c55e' }
  if (dir === 'RESISTANCE') return { status, dir: '🔴 Bearish', dirColor: '#ef4444' }
  return { status, dir: '⚪ Neutral', dirColor: '#64748b' }
}

function buildPayUpDown(d) {
  const upCount = Number(d['pay_up_count_5m'] ?? 0)
  const downCount = Number(d['pay_down_count_5m'] ?? 0)
  const movDir = d['pay_movement_direction']

  if (upCount === 0 && downCount === 0) return { status: '—', dir: '—', dirColor: '#475569' }

  const parts = []
  if (upCount > 0) parts.push(`${upCount} pay up${upCount !== 1 ? 's' : ''}`)
  if (downCount > 0) parts.push(`${downCount} pay down${downCount !== 1 ? 's' : ''}`)
  const status = parts.join(', ')

  if (movDir === 'UP' || upCount > downCount) return { status, dir: '🟢 Urgencia ↑', dirColor: '#22c55e' }
  if (movDir === 'DOWN' || downCount > upCount) return { status, dir: '🔴 Urgencia ↓', dirColor: '#ef4444' }
  return { status, dir: '⚪ Mixto', dirColor: '#64748b' }
}

function buildPassiveAbsorption(d) {
  const active = d['passive_absorption_active']
  const satBid = d['sat_on_bid']
  const satOffer = d['sat_on_offer']
  const dir = d['passive_absorption_direction']

  if (!active && !satBid && !satOffer) return { status: '—', dir: '—', dirColor: '#475569' }

  let status = ''
  if (satBid && satOffer) status = 'Sat on Bid & Offer'
  else if (satBid) status = 'Sat on Bid'
  else if (satOffer) status = 'Sat on Offer'
  else status = 'Activa'

  if (satBid || dir === 'BID') return { status, dir: '🟢 Bullish', dirColor: '#22c55e' }
  if (satOffer || dir === 'ASK') return { status, dir: '🔴 Bearish', dirColor: '#ef4444' }
  return { status, dir: '⚪ Neutral', dirColor: '#64748b' }
}

function buildExhaustion(d) {
  const signal = d['exhaustion_signal']
  const above = d['exhaustion_above']
  const below = d['exhaustion_below']

  if (!signal && !above && !below) return { status: '—', dir: '—', dirColor: '#475569' }

  let status = signal || ''
  if (!status) {
    if (above && below) status = 'Vacío arriba y abajo'
    else if (above) status = 'Vacío arriba'
    else if (below) status = 'Vacío abajo'
  }

  if (above && !below) return { status, dir: '⚡ Fast move ↑', dirColor: '#22d3ee' }
  if (below && !above) return { status, dir: '⚡ Fast move ↓', dirColor: '#22d3ee' }
  return { status, dir: '⚡ Inestable', dirColor: '#22d3ee' }
}

function buildChanneling(d) {
  const active = d['channeling_active']
  const high = d['channeling_high']
  const low = d['channeling_low']
  const range = d['channeling_range']

  if (!active) return { status: '—', dir: '—', dirColor: '#475569' }

  const highStr = high ? fmtUSD(high) : '?'
  const lowStr = low ? fmtUSD(low) : '?'
  const rangeStr = range ? ` (rango ${fmtUSD(range)})` : ''
  const status = `${lowStr} - ${highStr}${rangeStr}`
  return { status, dir: `📊 Rango${range ? ` ${fmtUSD(range)}` : ''}`, dirColor: '#94a3b8' }
}

// ── Component ─────────────────────────────────────────────────────────────────

const SIGNAL_ROWS = [
  { label: 'Pulling', build: buildPulling },
  { label: 'Stacking', build: buildStacking },
  { label: 'Walls', build: buildWalls },
  { label: 'LTHT', build: buildLTHT },
  { label: 'Spoofing', build: buildSpoofing },
  { label: 'Layering', build: buildLayering },
  { label: 'Flipping', build: buildFlipping },
  { label: 'Pay Up/Down', build: buildPayUpDown },
  { label: 'Abs. Pasiva', build: buildPassiveAbsorption },
  { label: 'Exhaustion', build: buildExhaustion },
  { label: 'Channeling', build: buildChanneling },
]

export default function DepthSignalsPanel() {
  const depth = useStore(useShallow((s) => s.indicators?.depth ?? {}))

  const rows = SIGNAL_ROWS.map(({ label, build }) => ({
    label,
    ...build(depth),
  }))

  const activeCount = rows.filter((r) => r.status !== '—').length

  return (
    <div className="rounded" style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b' }}>
      {/* Header */}
      <div
        className="px-4 py-2 flex items-center gap-2 flex-shrink-0"
        style={{ borderBottom: '1px solid #1e293b' }}
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#a855f7' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">DEPTH SIGNALS — PROFUNDIDAD</span>
        {activeCount > 0 && (
          <span
            className="ml-auto text-xs font-bold"
            style={{
              backgroundColor: '#581c87',
              color: '#d8b4fe',
              borderRadius: '4px',
              padding: '1px 6px',
            }}
          >
            {activeCount} activas
          </span>
        )}
      </div>

      {/* Table */}
      <div className="font-mono text-xs">
        {/* Column headers */}
        <div
          className="grid px-3 py-1 font-semibold"
          style={{
            gridTemplateColumns: '90px 1fr 110px',
            borderBottom: '1px solid #1e293b',
            color: '#475569',
          }}
        >
          <span>Indicador</span>
          <span>Estado</span>
          <span className="text-right">Dirección</span>
        </div>

        {rows.map(({ label, status, dir, dirColor: dc }, i) => (
          <div
            key={label}
            className="grid px-3 py-1"
            style={{
              gridTemplateColumns: '90px 1fr 110px',
              borderBottom: '1px solid #0d1520',
              backgroundColor: i % 2 === 0 ? 'transparent' : 'rgba(255,255,255,0.015)',
            }}
          >
            <span style={{ color: '#64748b', fontWeight: 600 }}>{label}</span>
            <span
              style={{
                color: status === '—' ? '#475569' : '#94a3b8',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap',
              }}
            >
              {status}
            </span>
            <span className="text-right" style={{ color: dc }}>
              {dir}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}
