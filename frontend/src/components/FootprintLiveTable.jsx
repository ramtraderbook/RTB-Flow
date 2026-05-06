import { useEffect, useMemo, useState } from 'react'
import useStore from '../hooks/useStore'
import { TF_ROLE_COLORS, tfColor } from '../utils/colors'
import { formatNumber } from '../utils/format'

const BG = '#111827'
const BG_ALT = '#0d1117'
const BG_ROW = '#0f172a'
const BORDER = '#1e293b'
const TEXT = '#e2e8f0'
const TEXT_DIM = '#94a3b8'
const MUTED = '#475569'
const GREEN = '#22c55e'
const RED = '#ef4444'
const YELLOW = '#f59e0b'
const HEARTBEAT_STALE_TIMEOUT = 60000
const MARKET_DATA_STALE_TIMEOUT = 90000
const FOOTPRINT_STALE_TIMEOUT = 90000
const EMPTY_OBJECT = {}

const FOOTPRINT_TFS = [
  { tf: '1h', role: 'Intradía-L' },
  { tf: '4h', role: 'Contexto/IA' },
  { tf: '1D', role: 'Macro/IA' },
]

const FOOTPRINT_VISUAL_GROUP_BY_TF = {
  '1h': 10,
  '4h': 100,
  '1D': 250,
}

function regroupFootprintProfile(profile, visualGroup) {
  if (!Array.isArray(profile) || profile.length === 0) {
    return {
      profile: [],
      levels: 0,
      vpoc: 0,
      pocDelta: 0,
      maxShare: 1,
    }
  }

  const grouped = new Map()

  for (const row of profile) {
    const price = Number(row.price || 0)
    const bucket = Math.floor(price / visualGroup) * visualGroup
    const current = grouped.get(bucket) || {
      price: bucket,
      buy_vol: 0,
      sell_vol: 0,
      total_vol: 0,
      trade_count: 0,
    }

    current.buy_vol += Number(row.buy_vol || 0)
    current.sell_vol += Number(row.sell_vol || 0)
    current.total_vol += Number(row.total_vol || 0)
    current.trade_count += Number(row.trade_count || 0)

    grouped.set(bucket, current)
  }

  const groupedProfile = Array.from(grouped.values())
    .sort((a, b) => a.price - b.price)

  const totalVol = groupedProfile.reduce((sum, row) => sum + row.total_vol, 0)
  const vpocRow = groupedProfile.reduce((best, row) => {
    if (!best || row.total_vol > best.total_vol) return row
    return best
  }, null)

  const enriched = groupedProfile.map((row) => {
    const delta = row.buy_vol - row.sell_vol
    const sharePct = totalVol > 0 ? (row.total_vol / totalVol) * 100 : 0
    const buyPct = row.total_vol > 0 ? (row.buy_vol / row.total_vol) * 100 : 0
    const sellPct = row.total_vol > 0 ? (row.sell_vol / row.total_vol) * 100 : 0
    return {
      ...row,
      delta,
      share_pct: sharePct,
      buy_pct: buyPct,
      sell_pct: sellPct,
      is_vpoc: vpocRow ? row.price === vpocRow.price : false,
    }
  })

  const maxShare = enriched.reduce((max, row) => Math.max(max, row.share_pct || 0), 0) || 1

  return {
    profile: enriched,
    levels: enriched.length,
    vpoc: vpocRow?.price || 0,
    pocDelta: vpocRow ? (vpocRow.buy_vol - vpocRow.sell_vol) : 0,
    maxShare,
  }
}

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '—'
  const total = Math.max(0, Math.round(seconds))
  const h = Math.floor(total / 3600)
  const m = Math.floor((total % 3600) / 60)
  const s = total % 60
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m ${String(s).padStart(2, '0')}s`
  if (m > 0) return `${m}m ${String(s).padStart(2, '0')}s`
  return `${s}s`
}

function formatClock(ts) {
  if (!ts) return '—'
  const d = new Date(ts)
  const hh = String(d.getUTCHours()).padStart(2, '0')
  const mm = String(d.getUTCMinutes()).padStart(2, '0')
  const ss = String(d.getUTCSeconds()).padStart(2, '0')
  return `${hh}:${mm}:${ss} UTC`
}

function MetricChip({ label, value, color, bg }) {
  return (
    <div className="rounded px-2 py-1 flex flex-col gap-0.5" style={{ backgroundColor: bg, border: `1px solid ${color}33` }}>
      <span className="text-[9px] uppercase tracking-widest" style={{ color: TEXT_DIM }}>{label}</span>
      <span className="font-mono text-[11px] font-semibold" style={{ color }}>{value}</span>
    </div>
  )
}

function TfPill({ tf, role, active, onClick }) {
  const palette = TF_ROLE_COLORS[role] || { bg: '#0d1117', text: '#94a3b8' }
  return (
    <button
      type="button"
      onClick={onClick}
      className="rounded px-3 py-2 text-left transition-all"
      style={{
        backgroundColor: active ? palette.bg : BG_ALT,
        color: active ? palette.text : TEXT_DIM,
        border: active ? `1px solid ${palette.text}88` : `1px solid ${BORDER}`,
        boxShadow: active ? `0 0 0 1px ${palette.text}22 inset` : 'none',
      }}
    >
      <div className="flex items-center justify-between gap-3">
        <span className="font-semibold tracking-widest text-[11px]">{tf}</span>
        <span className="text-[9px] uppercase opacity-80">{role}</span>
      </div>
      <div className="mt-1 text-[9px] uppercase tracking-[0.2em] opacity-70">{active ? 'Live bar' : 'Selector'}</div>
    </button>
  )
}

export default function FootprintLiveTable() {
  const connected = useStore((s) => s.connected)
  const connectedAt = useStore((s) => s.connectedAt)
  const lastHeartbeatAt = useStore((s) => s.lastHeartbeatAt)
  const lastMarketDataAt = useStore((s) => s.lastMarketDataAt)
  const indicators = useStore((s) => s.indicators)
  const orderflow = indicators?.orderflow
  const [activeTf, setActiveTf] = useState('1h')
  const [nowTs, setNowTs] = useState(() => Date.now())

  useEffect(() => {
    const timer = setInterval(() => setNowTs(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])

  const safeActiveTf = FOOTPRINT_TFS.some((item) => item.tf === activeTf) ? activeTf : '1h'
  const activeConfig = FOOTPRINT_TFS.find((item) => item.tf === safeActiveTf) || FOOTPRINT_TFS[0]
  const rolePalette = TF_ROLE_COLORS[activeConfig.role] || { bg: BG_ALT, text: tfColor(safeActiveTf) }

  const state = useMemo(() => {
    const module = orderflow || EMPTY_OBJECT
    const rawProfile = module[`footprint_live_profile_${safeActiveTf}`] || []
    const totalBuy = module[`footprint_live_total_buy_${safeActiveTf}`] ?? rawProfile.reduce((sum, row) => sum + (row.buy_vol || 0), 0)
    const totalSell = module[`footprint_live_total_sell_${safeActiveTf}`] ?? rawProfile.reduce((sum, row) => sum + (row.sell_vol || 0), 0)
    const totalVol = module[`footprint_live_total_vol_${safeActiveTf}`] ?? rawProfile.reduce((sum, row) => sum + (row.total_vol || 0), 0)
    const progress = module[`footprint_live_progress_pct_${safeActiveTf}`] ?? 0
    const remaining = module[`footprint_live_remaining_s_${safeActiveTf}`] ?? 0
    const elapsed = module[`footprint_live_elapsed_s_${safeActiveTf}`] ?? 0
    const startTs = module[`footprint_live_start_ts_${safeActiveTf}`] || null
    const endTs = module[`footprint_live_end_ts_${safeActiveTf}`] || null
    const stateLabel = module[`footprint_live_state_${safeActiveTf}`] || 'AWAITING_TRADES'
    const lastTradeTs = module[`footprint_live_last_trade_ts_${safeActiveTf}`] || null
    const seeded = Boolean(module[`footprint_live_seeded_${safeActiveTf}`])
    const realTradeCount = Number(module[`footprint_live_trade_count_${safeActiveTf}`] || 0)
    const visualGroup = FOOTPRINT_VISUAL_GROUP_BY_TF[safeActiveTf] || 10
    const visual = regroupFootprintProfile(rawProfile, visualGroup)

    return {
      profile: visual.profile,
      totalBuy,
      totalSell,
      totalVol,
      levels: visual.levels,
      vpoc: visual.vpoc,
      pocDelta: visual.pocDelta,
      progress,
      remaining,
      elapsed,
      startTs,
      endTs,
      stateLabel,
      lastTradeTs,
      seeded,
      realTradeCount,
      maxShare: visual.maxShare,
      visualGroup,
    }
  }, [safeActiveTf, orderflow])

  const wsAgeRef = lastHeartbeatAt || connectedAt
  const wsAgeMs = connected && wsAgeRef ? nowTs - wsAgeRef : Number.POSITIVE_INFINITY
  const feedAgeRef = lastMarketDataAt || connectedAt
  const feedAgeMs = connected && feedAgeRef ? nowTs - feedAgeRef : Number.POSITIVE_INFINITY
  const footprintAgeMs = state.lastTradeTs ? nowTs - state.lastTradeTs : Number.POSITIVE_INFINITY
  const isWsFresh = connected && wsAgeMs <= HEARTBEAT_STALE_TIMEOUT
  const isFeedFresh = connected && feedAgeMs <= MARKET_DATA_STALE_TIMEOUT
  const isFootprintFresh = isFeedFresh && (state.stateLabel === 'AWAITING_TRADES' || footprintAgeMs <= FOOTPRINT_STALE_TIMEOUT)
  const isLive = isFootprintFresh

  const hasTiming = Boolean(state.startTs && state.endTs && state.endTs > state.startTs)
  const liveElapsed = isLive && hasTiming ? Math.max(0, (nowTs - state.startTs) / 1000) : state.elapsed
  const liveRemaining = isLive && hasTiming ? Math.max(0, (state.endTs - nowTs) / 1000) : state.remaining
  const liveProgress = isLive && hasTiming ? Math.min(100, Math.max(0, ((nowTs - state.startTs) / (state.endTs - state.startTs)) * 100)) : state.progress

  let freshnessLabel = 'LIVE'
  if (!connected) {
    freshnessLabel = 'DISCONNECTED'
  } else if (!isWsFresh) {
    freshnessLabel = 'HEARTBEAT STALE'
  } else if (!isFeedFresh) {
    freshnessLabel = 'STALE FEED'
  } else if (state.stateLabel === 'AWAITING_TRADES') {
    freshnessLabel = 'AWAITING TRADES'
  } else if (!isFootprintFresh) {
    freshnessLabel = 'STALE FOOTPRINT'
  }

  const freshnessTone = !connected || !isFeedFresh || !isFootprintFresh ? RED : (isWsFresh ? GREEN : YELLOW)

  const vpoColor = state.vpoc ? YELLOW : TEXT_DIM
  const activeRoleBg = rolePalette.bg || BG_ALT

  return (
    <div className="rounded" style={{ backgroundColor: BG, border: `1px solid ${BORDER}`, height: '100%', display: 'flex', flexDirection: 'column', overflow: 'hidden' }}>
      {/* Header */}
      <div className="px-4 py-2 flex items-center justify-between gap-3" style={{ borderBottom: `1px solid ${BORDER}` }}>
        <div className="flex items-center gap-2 min-w-0">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: tfColor(activeTf) }} />
          <div className="min-w-0">
            <div className="text-sm font-semibold tracking-widest" style={{ color: TEXT }}>LIVE FOOTPRINT</div>
            <div className="text-[10px] uppercase tracking-[0.18em]" style={{ color: TEXT_DIM }}>
              Barra por nivel de precio · {activeConfig.role} · Grupo visual ${state.visualGroup}
            </div>
          </div>
        </div>
        <div className="text-right text-[10px]" style={{ color: TEXT_DIM }}>
          <div>
            <span>TF activo: </span>
              <span style={{ color: tfColor(safeActiveTf), fontWeight: 700 }}>{safeActiveTf}</span>
          </div>
          <div style={{ color: freshnessTone, fontWeight: 700 }}>{freshnessLabel}</div>
          <div>HB {formatDuration(wsAgeMs / 1000)} · Feed {formatDuration(feedAgeMs / 1000)} · FP {formatDuration(footprintAgeMs / 1000)}</div>
          <div>{formatClock(state.startTs)} → {formatClock(state.endTs)}</div>
        </div>
      </div>

      {/* Selector */}
      <div className="px-3 py-3 grid grid-cols-3 gap-2" style={{ backgroundColor: BG_ALT, borderBottom: `1px solid ${BORDER}` }}>
        {FOOTPRINT_TFS.map((item) => (
          <TfPill
            key={item.tf}
            tf={item.tf}
            role={item.role}
            active={safeActiveTf === item.tf}
            onClick={() => setActiveTf(item.tf)}
          />
        ))}
      </div>

      {/* Resumen vivo */}
      <div className="px-3 py-3" style={{ borderBottom: `1px solid ${BORDER}` }}>
        <div className="flex items-center justify-between gap-3 mb-2 text-[10px] uppercase tracking-widest" style={{ color: TEXT_DIM }}>
          <span>{isLive ? 'Progreso de la barra' : 'Progreso congelado'}</span>
          <span style={{ color: freshnessTone }}>{formatNumber(liveProgress, 1)}%</span>
        </div>
        <div className="h-2 rounded overflow-hidden" style={{ backgroundColor: BG_ROW, border: `1px solid ${BORDER}` }}>
          <div
            className="h-full rounded"
            style={{ width: `${liveProgress}%`, background: `linear-gradient(90deg, ${freshnessTone}, ${rolePalette.text})`, transition: isLive ? 'width 0.4s ease' : 'none', opacity: isLive ? 1 : 0.65 }}
          />
        </div>
        <div className="mt-2 flex items-center justify-between text-[10px]" style={{ color: TEXT_DIM }}>
          <span>Restante: <span style={{ color: freshnessTone, fontWeight: 700 }}>{formatDuration(liveRemaining)}</span></span>
          <span>Transcurrido: <span style={{ color: freshnessTone, fontWeight: 700 }}>{formatDuration(liveElapsed)}</span></span>
        </div>
        {!isLive && (
          <div className="mt-2 text-[10px] uppercase tracking-[0.18em]" style={{ color: TEXT_DIM }}>
            Última heartbeat: <span style={{ color: freshnessTone, fontWeight: 700 }}>{formatDuration(wsAgeMs / 1000)}</span>
            {' · '}
            Feed: <span style={{ color: freshnessTone, fontWeight: 700 }}>{formatDuration(feedAgeMs / 1000)}</span>
          </div>
        )}
      </div>

      {/* Métricas */}
      <div className="px-3 py-3 grid grid-cols-2 gap-2" style={{ borderBottom: `1px solid ${BORDER}` }}>
        <MetricChip
          label="VPOC"
          value={
            state.vpoc
              ? (state.seeded && state.realTradeCount < 50
                  ? `${formatNumber(state.vpoc, 0)} ~APROX`
                  : formatNumber(state.vpoc, 0))
              : '—'
          }
          color={vpoColor}
          bg={state.vpoc ? '#f59e0b14' : BG_ALT}
        />
        <MetricChip label="Delta VPOC" value={formatNumber(state.pocDelta, 4)} color={state.pocDelta >= 0 ? GREEN : RED} bg={state.pocDelta >= 0 ? '#22c55e14' : '#ef444414'} />
        <MetricChip label="Buy" value={`${formatNumber(state.totalBuy, 4)} BTC`} color={GREEN} bg="#052e16" />
        <MetricChip label="Sell" value={`${formatNumber(state.totalSell, 4)} BTC`} color={RED} bg="#450a0a" />
        <MetricChip label="Volumen" value={`${formatNumber(state.totalVol, 4)} BTC`} color={rolePalette.text} bg={activeRoleBg} />
        <MetricChip label="Niveles" value={`${state.levels}`} color={TEXT} bg={BG_ALT} />
      </div>

      {/* Lista de niveles */}
      <div className="px-2 py-2" style={{ flex: 1, overflowY: 'auto' }}>
        <div className="grid px-2 py-1 text-[10px] uppercase tracking-widest font-semibold" style={{ gridTemplateColumns: '84px minmax(0,1fr) 132px', color: MUTED, borderBottom: `1px solid ${BORDER}` }}>
          <span>Precio</span>
          <span>Huella</span>
          <span className="text-right">Buy / Sell / Δ</span>
        </div>

        {state.profile.length === 0 ? (
          <div className="px-3 py-8 text-center" style={{ color: TEXT_DIM }}>
            <div className="text-sm font-semibold mb-1">{isLive ? 'Esperando huella viva…' : 'Feed sin datos frescos'}</div>
            <div className="text-[10px] uppercase tracking-[0.18em]">{isLive ? 'La barra se arma con el flujo agresivo y se reinicia al cierre del TF.' : 'La vista queda congelada hasta que el WS se recupere y lleguen datos nuevos.'}</div>
          </div>
        ) : (
          state.profile
            .slice()
            .sort((a, b) => b.price - a.price)
            .map((row) => {
              const isVpoc = Boolean(row.is_vpoc) || (state.vpoc && row.price === state.vpoc)
              const sharePct = row.share_pct || 0
              const widthPct = Math.max(8, (sharePct / state.maxShare) * 100)
              const buyPct = row.buy_pct ?? ((row.total_vol || 0) > 0 ? (row.buy_vol / row.total_vol) * 100 : 0)
              const sellPct = row.sell_pct ?? ((row.total_vol || 0) > 0 ? (row.sell_vol / row.total_vol) * 100 : 0)
              const delta = row.delta ?? ((row.buy_vol || 0) - (row.sell_vol || 0))

              return (
                <div
                  key={row.price}
                  className="grid items-center gap-2 px-2 py-1.5"
                  style={{
                    gridTemplateColumns: '84px minmax(0,1fr) 132px',
                    borderBottom: `1px solid ${BORDER}`,
                    backgroundColor: isVpoc ? 'rgba(245, 158, 11, 0.08)' : 'transparent',
                    boxShadow: isVpoc ? 'inset 0 0 0 1px rgba(245, 158, 11, 0.18)' : 'none',
                  }}
                >
                  <div className="flex flex-col leading-tight">
                    <span className="font-mono text-[12px] font-semibold" style={{ color: isVpoc ? YELLOW : TEXT }}>
                      {formatNumber(row.price, 0)}
                    </span>
                    <span className="text-[9px] uppercase tracking-widest" style={{ color: isVpoc ? YELLOW : TEXT_DIM }}>
                      {row.trade_count || 0} trades
                    </span>
                  </div>

                  <div className="relative h-7 flex items-center">
                    <div className="relative h-5 rounded overflow-hidden" style={{ width: `${widthPct}%`, minWidth: '100px', maxWidth: '100%', backgroundColor: '#050816', border: `1px solid ${isVpoc ? YELLOW : BORDER}` }}>
                      <div className="absolute inset-0 flex">
                        <div
                          style={{
                            width: `${buyPct}%`,
                            background: `linear-gradient(90deg, rgba(34,197,94,0.92), rgba(34,197,94,0.58))`,
                            transition: 'width 0.35s ease',
                          }}
                        />
                        <div
                          style={{
                            width: `${sellPct}%`,
                            background: `linear-gradient(90deg, rgba(239,68,68,0.58), rgba(239,68,68,0.92))`,
                            transition: 'width 0.35s ease',
                          }}
                        />
                      </div>
                      <div className="absolute inset-0 flex items-center justify-between px-2 text-[9px] font-mono font-semibold" style={{ color: TEXT }}>
                        <span>{formatNumber(sharePct, 1)}%</span>
                        {isVpoc && <span style={{ color: YELLOW }}>VPOC</span>}
                      </div>
                    </div>
                  </div>

                  <div className="text-right font-mono text-[10px] leading-tight">
                    <div>
                      <span style={{ color: GREEN }}>{formatNumber(row.buy_vol || 0, 4)}</span>
                      <span style={{ color: TEXT_DIM }}> / </span>
                      <span style={{ color: RED }}>{formatNumber(row.sell_vol || 0, 4)}</span>
                      <span style={{ color: TEXT_DIM }}> / </span>
                      <span style={{ color: delta >= 0 ? GREEN : RED }}>{delta >= 0 ? '+' : ''}{formatNumber(delta, 4)}</span>
                    </div>
                    <div className="text-[9px]" style={{ color: TEXT_DIM }}>
                      {formatNumber(buyPct, 1)}% vs {formatNumber(sellPct, 1)}%
                    </div>
                  </div>
                </div>
              )
            })
        )}
      </div>
    </div>
  )
}
