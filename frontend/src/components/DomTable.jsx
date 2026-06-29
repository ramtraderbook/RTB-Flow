import { useMemo, useRef, useEffect, useState, useCallback } from 'react'
import useStore from '../hooks/useStore'
import { formatPriceLevel, formatNumber } from '../utils/format'

// ── Presets de agrupación ──────────────────────────────────────────
const GROUP_PRESETS = [10, 25, 50, 100, 250, 500, 1000]
const DEFAULT_GROUP = 10  // Debe coincidir con DOM_BASE_GROUP del backend ($10)
const DOM_RENDER_THROTTLE_MS = 750

// ── Helpers ────────────────────────────────────────────────────────
function formatQty(val) {
  if (!val || val === 0) return ''
  if (val >= 1000) return `${formatNumber(val / 1000, 1)}K`
  if (val >= 100) return formatNumber(val, 0)
  if (val >= 10) return formatNumber(val, 1)
  return formatNumber(val, 2)
}

function formatElapsed(footprintStart, now) {
  if (!footprintStart) return ''
  const secs = Math.max(0, now - Math.floor(footprintStart))
  const h = Math.floor(secs / 3600)
  const m = Math.floor((secs % 3600) / 60)
  if (h > 0) return `${h}h ${m}m`
  return `${m}m`
}

// Helper para barra de volumen (color gris neutro)
function volBarBg(volume, maxVol) {
  if (!volume || !maxVol || volume === 0) return 'transparent'
  const intensity = Math.min(volume / maxVol, 1) * 0.35
  return `rgba(148, 163, 184, ${intensity})`  // gray-400 con opacidad
}

/**
 * Agrupa niveles crudos del backend en buckets del tamaño indicado.
 * También reagrupa footprint data (buys/sells por nivel).
 */
function groupRawLevels(rawBids, rawAsks, footprint, groupSize, currentPrice, maxLevels = 40) {
  if (!currentPrice) return { askLevels: [], bidLevels: [] }

  const gs = groupSize
  const currentBucket = Math.floor(currentPrice / gs) * gs

  // Agrupar asks en buckets
  const askBuckets = {}
  for (const [price, qty] of rawAsks) {
    const key = Math.floor(price / gs) * gs
    askBuckets[key] = (askBuckets[key] || 0) + qty
  }

  // Agrupar bids en buckets
  const bidBuckets = {}
  for (const [price, qty] of rawBids) {
    const key = Math.floor(price / gs) * gs
    bidBuckets[key] = (bidBuckets[key] || 0) + qty
  }

  // Agrupar footprint en buckets
  const fpBuckets = {}  // key → {buys, sells}
  if (footprint) {
    for (const [priceStr, [buys, sells]] of Object.entries(footprint)) {
      const price = Number(priceStr)
      const key = Math.floor(price / gs) * gs
      if (!fpBuckets[key]) fpBuckets[key] = { buys: 0, sells: 0 }
      fpBuckets[key].buys += buys
      fpBuckets[key].sells += sells
    }
  }

  // Construir asks — SOLO con data (pasiva o agresiva)
  const askLevels = []
  // Unir keys de asks pasivas y footprint
  const allAskKeys = new Set([
    ...Object.keys(askBuckets).map(Number),
    ...Object.keys(fpBuckets).map(Number).filter((k) => k > currentBucket),
  ])
  const sortedAskKeys = [...allAskKeys].filter((k) => k > currentBucket).sort((a, b) => a - b)

  for (const key of sortedAskKeys.slice(0, maxLevels)) {
    const fp = fpBuckets[key] || { buys: 0, sells: 0 }
    askLevels.push({
      price: key,
      ask_qty: askBuckets[key] || 0,
      buys: fp.buys,
      sells: fp.sells,
      delta: fp.buys - fp.sells,
      volume: fp.buys + fp.sells,
    })
  }

  // Construir bids — SOLO con data (pasiva o agresiva)
  const bidLevels = []
  const allBidKeys = new Set([
    ...Object.keys(bidBuckets).map(Number),
    ...Object.keys(fpBuckets).map(Number).filter((k) => k <= currentBucket),
  ])
  const sortedBidKeys = [...allBidKeys].filter((k) => k <= currentBucket).sort((a, b) => b - a)

  for (const key of sortedBidKeys.slice(0, maxLevels)) {
    const fp = fpBuckets[key] || { buys: 0, sells: 0 }
    bidLevels.push({
      price: key,
      bid_qty: bidBuckets[key] || 0,
      buys: fp.buys,
      sells: fp.sells,
      delta: fp.buys - fp.sells,
      volume: fp.buys + fp.sells,
    })
  }

  // Asks se muestran de mayor a menor
  askLevels.sort((a, b) => b.price - a.price)

  return { askLevels, bidLevels }
}

// ── Color helpers ─────────────────────────────────────────────────
function deltaColor(delta) {
  if (delta > 0) return '#22c55e'
  if (delta < 0) return '#ef4444'
  return '#475569'
}

function deltaBg(delta, maxDelta) {
  if (!maxDelta || delta === 0) return 'transparent'
  const intensity = Math.min(Math.abs(delta) / maxDelta, 1) * 0.25
  if (delta > 0) return `rgba(34, 197, 94, ${intensity})`
  return `rgba(239, 68, 68, ${intensity})`
}

function fpCellBg(val, maxVal, isBuy) {
  if (!val || !maxVal) return 'transparent'
  const intensity = Math.min(val / maxVal, 1) * 0.3
  if (isBuy) return `rgba(34, 197, 94, ${intensity})`
  return `rgba(239, 68, 68, ${intensity})`
}

// ── Componente ────────────────────────────────────────────────────
export default function DomTable() {
  const connected = useStore((s) => s.connected)
  const [domView, setDomView] = useState(() => {
    const state = useStore.getState()
    return {
      dom: state.dom,
      currentPrice: state.price.last,
    }
  })
  const scrollRef = useRef(null)
  const priceRowRef = useRef(null)
  const hasScrolled = useRef(false)
  const pendingDomViewRef = useRef(null)
  const domFlushTimerRef = useRef(null)
  const lastDomFlushAtRef = useRef(0)

  const [groupSize, setGroupSize] = useState(DEFAULT_GROUP)
  const [customInput, setCustomInput] = useState('')
  const [showCustom, setShowCustom] = useState(false)
  const [now, setNow] = useState(() => Math.floor(Date.now() / 1000))

  const flushDomView = useCallback(() => {
    if (domFlushTimerRef.current) {
      clearTimeout(domFlushTimerRef.current)
      domFlushTimerRef.current = null
    }

    const pending = pendingDomViewRef.current
    if (!pending) return

    pendingDomViewRef.current = null
    lastDomFlushAtRef.current = Date.now()
    setDomView(pending)
  }, [])

  useEffect(() => {
    const unsubscribe = useStore.subscribe((state, prevState) => {
      if (state.dom === prevState.dom && state.price.last === prevState.price.last) return

      pendingDomViewRef.current = {
        dom: state.dom,
        currentPrice: state.price.last,
      }

      const elapsed = Date.now() - lastDomFlushAtRef.current
      if (elapsed >= DOM_RENDER_THROTTLE_MS) {
        flushDomView()
        return
      }

      if (domFlushTimerRef.current) return

      domFlushTimerRef.current = setTimeout(() => {
        flushDomView()
      }, DOM_RENDER_THROTTLE_MS - elapsed)
    })

    return () => {
      unsubscribe()
      if (domFlushTimerRef.current) {
        clearTimeout(domFlushTimerRef.current)
        domFlushTimerRef.current = null
      }
      pendingDomViewRef.current = null
    }
  }, [flushDomView])

  // Actualizar reloj cada 30s para elapsed time del footprint
  useEffect(() => {
    const id = setInterval(() => setNow(Math.floor(Date.now() / 1000)), 30000)
    return () => clearInterval(id)
  }, [])

  const dom = domView.dom
  const currentPrice = domView.currentPrice
  const hasData = (dom.bids?.length || 0) > 0 || (dom.asks?.length || 0) > 0

  // Reagrupar en el frontend según el groupSize seleccionado
  const { askLevels, bidLevels } = useMemo(
    () => groupRawLevels(dom.bids || [], dom.asks || [], dom.footprint || {}, groupSize, currentPrice),
    [dom, groupSize, currentPrice]
  )

  // Max quantities for bar scaling
  const maxAskQty = useMemo(
    () => Math.max(...askLevels.map((l) => l.ask_qty || 0), 1),
    [askLevels]
  )
  const maxBidQty = useMemo(
    () => Math.max(...bidLevels.map((l) => l.bid_qty || 0), 1),
    [bidLevels]
  )

  // Max footprint values for heatmap intensity
  const allLevels = useMemo(() => [...askLevels, ...bidLevels], [askLevels, bidLevels])
  const maxBuys = useMemo(() => Math.max(...allLevels.map((l) => l.buys || 0), 1), [allLevels])
  const maxSells = useMemo(() => Math.max(...allLevels.map((l) => l.sells || 0), 1), [allLevels])
  const maxDelta = useMemo(
    () => Math.max(...allLevels.map((l) => Math.abs(l.delta || 0)), 1),
    [allLevels]
  )

  // Max volume for bar scaling in VOL column
  const maxVol = useMemo(
    () => Math.max(...allLevels.map((l) => l.volume || 0), 1),
    [allLevels]
  )

  // Centra el scroll en la fila del precio actual
  const centerOnPrice = useCallback(() => {
    if (priceRowRef.current && scrollRef.current) {
      const container = scrollRef.current
      const row = priceRowRef.current
      const scrollTarget = row.offsetTop - container.clientHeight / 2 + row.clientHeight / 2
      container.scrollTop = scrollTarget
    }
  }, [])

  // Auto-scroll to center on price row on first load
  useEffect(() => {
    if (!hasScrolled.current && priceRowRef.current && scrollRef.current) {
      centerOnPrice()
      hasScrolled.current = true
    }
  }, [askLevels.length, centerOnPrice])

  const handleCustomSubmit = useCallback(() => {
    const val = parseInt(customInput, 10)
    if (val && val >= 1 && val <= 10000) {
      setGroupSize(val)
      setShowCustom(false)
      setCustomInput('')
    }
  }, [customInput])

  // ── Grid template ─────────────────────────────────────────────────
  // BIDS | BUYS | PRICE | SELLS | ASKS | DELTA | VOL
  // Aumentado para que quepan los datos completos
  const gridCols = '60px 48px 100px 48px 60px 55px 75px'

  if (!hasData) {
    return (
      <div
        className="rounded flex flex-col h-full"
        style={{ backgroundColor: '#111827', border: '1px solid #1e293b', opacity: connected ? 1 : 0.55, transition: 'opacity 0.3s ease' }}
      >
        <div className="px-4 py-2 flex items-center gap-2" style={{ borderBottom: '1px solid #1e293b' }}>
          <div className="w-1 h-4 rounded" style={{ backgroundColor: '#22c55e' }} />
          <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">DOM</span>
          {!connected && (
            <span style={{ color: '#f59e0b', fontSize: '9px', fontWeight: 600 }}>Reconectando…</span>
          )}
        </div>
        <div className="flex-1 flex items-center justify-center text-sm" style={{ color: '#475569' }}>
          Esperando datos del DOM...
        </div>
      </div>
    )
  }

  return (
    <div
      className="rounded flex flex-col"
      style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b', height: '100%', opacity: connected ? 1 : 0.55, transition: 'opacity 0.3s ease' }}
    >
      {/* Header with group size selector */}
      <div
        className="px-2 py-1.5 flex items-center gap-1 flex-shrink-0 flex-wrap"
        style={{ borderBottom: '1px solid #1e293b' }}
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#22c55e' }} />
        <span className="text-xs font-semibold tracking-widest text-[#94a3b8]">DOM</span>
        {!connected && (
          <span style={{ color: '#f59e0b', fontSize: '9px', fontWeight: 600 }}>Reconectando…</span>
        )}

        <div className="flex items-center gap-0.5 ml-auto">
          <button
            onClick={centerOnPrice}
            className="px-1 py-0.5 rounded transition-colors"
            style={{
              backgroundColor: 'transparent',
              color: '#94a3b8',
              border: '1px solid #1e293b',
              cursor: 'pointer',
              fontSize: '10px',
              fontFamily: 'monospace',
              marginRight: '4px',
            }}
            title="Centrar en precio actual"
          >
            ⊕
          </button>
          {GROUP_PRESETS.map((preset) => (
            <button
              key={preset}
              onClick={() => { setGroupSize(preset); setShowCustom(false) }}
              className="px-1 py-0.5 rounded transition-colors"
              style={{
                backgroundColor: groupSize === preset && !showCustom ? '#1e3a5f' : 'transparent',
                color: groupSize === preset && !showCustom ? '#60a5fa' : '#475569',
                border: `1px solid ${groupSize === preset && !showCustom ? '#2563eb' : '#1e293b'}`,
                cursor: 'pointer',
                fontSize: '9px',
                fontFamily: 'monospace',
              }}
            >
              {preset >= 1000 ? `${preset / 1000}K` : preset}
            </button>
          ))}

          {showCustom ? (
            <div className="flex items-center gap-0.5">
              <input
                type="number"
                value={customInput}
                onChange={(e) => setCustomInput(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && handleCustomSubmit()}
                placeholder="$"
                className="w-12 px-1 py-0.5 rounded text-center"
                style={{
                  backgroundColor: '#0f172a', color: '#e2e8f0',
                  border: '1px solid #2563eb', outline: 'none',
                  fontSize: '9px', fontFamily: 'monospace',
                }}
                autoFocus
                min="1"
                max="10000"
              />
              <button onClick={handleCustomSubmit} style={{ color: '#22c55e', cursor: 'pointer', fontSize: '10px' }}>✓</button>
              <button onClick={() => setShowCustom(false)} style={{ color: '#ef4444', cursor: 'pointer', fontSize: '10px' }}>✕</button>
            </div>
          ) : (
            <button
              onClick={() => setShowCustom(true)}
              className="px-1 py-0.5 rounded"
              style={{
                backgroundColor: !GROUP_PRESETS.includes(groupSize) ? '#1e3a5f' : 'transparent',
                color: !GROUP_PRESETS.includes(groupSize) ? '#60a5fa' : '#475569',
                border: `1px solid ${!GROUP_PRESETS.includes(groupSize) ? '#2563eb' : '#1e293b'}`,
                cursor: 'pointer',
                fontSize: '9px',
                fontFamily: 'monospace',
              }}
              title="Valor personalizado"
            >
              {!GROUP_PRESETS.includes(groupSize) ? `$${groupSize}` : '···'}
            </button>
          )}
        </div>
      </div>

      {/* Column headers */}
      <div
        className="grid font-mono flex-shrink-0"
        style={{
          gridTemplateColumns: gridCols,
          borderBottom: '1px solid #1e293b',
          padding: '3px 4px',
          color: '#334155',
          fontSize: '9px',
          fontWeight: 700,
          letterSpacing: '0.06em',
        }}
      >
        <span className="text-right pr-1">BIDS</span>
        <span className="text-center" style={{ color: '#166534' }}>BUYS</span>
        <span className="text-center">PRICE</span>
        <span className="text-center" style={{ color: '#7f1d1d' }}>SELLS</span>
        <span className="text-left pl-1">ASKS</span>
        <span className="text-center" style={{ color: '#475569' }}>DELTA</span>
        <span className="text-center" style={{ color: '#6b7280' }}>VOL</span>
      </div>

      {/* Scrollable table */}
      <div ref={scrollRef} className="overflow-y-auto flex-1">

        {/* ── ASKS (above price, high→low) ── */}
        {askLevels.map((level) => {
          const pct = ((level.ask_qty || 0) / maxAskQty) * 100
          const hasPassive = (level.ask_qty || 0) > 0
          const hasFP = level.buys > 0 || level.sells > 0
          const hasVol = level.volume > 0
          return (
            <div
              key={`ask-${level.price}`}
              className="grid font-mono items-center"
              style={{
                gridTemplateColumns: gridCols,
                borderBottom: '1px solid #0d1520',
                minHeight: '20px',
                padding: '0 4px',
              }}
            >
              {/* BIDS — empty for asks side */}
              <div />

              {/* BUYS */}
              <div
                className="text-center text-xs"
                style={{
                  color: level.buys > 0 ? '#4ade80' : 'transparent',
                  backgroundColor: fpCellBg(level.buys, maxBuys, true),
                  fontSize: '10px',
                  fontWeight: 600,
                }}
              >
                {level.buys > 0 ? formatQty(level.buys) : ''}
              </div>

              {/* PRICE */}
              <div className="text-center text-xs" style={{ color: '#475569', fontWeight: 500 }}>
                {formatPriceLevel(level.price)}
              </div>

              {/* SELLS */}
              <div
                className="text-center text-xs"
                style={{
                  color: level.sells > 0 ? '#f87171' : 'transparent',
                  backgroundColor: fpCellBg(level.sells, maxSells, false),
                  fontSize: '10px',
                  fontWeight: 600,
                }}
              >
                {level.sells > 0 ? formatQty(level.sells) : ''}
              </div>

              {/* ASKS qty with bar */}
              <div className="relative flex items-center pl-1" style={{ minHeight: '18px' }}>
                <div
                  style={{
                    position: 'absolute', left: 0, top: 0, bottom: 0,
                    width: `${pct}%`,
                    backgroundColor: hasPassive ? 'rgba(225, 29, 72, 0.22)' : 'transparent',
                    borderLeft: hasPassive ? '2px solid rgba(225, 29, 72, 0.5)' : 'none',
                  }}
                />
                <span className="relative z-10" style={{ color: '#f43f5e', fontSize: '10px', fontWeight: 600 }}>
                  {hasPassive ? formatQty(level.ask_qty) : ''}
                </span>
              </div>

              {/* DELTA */}
              <div
                className="text-center text-xs"
                style={{
                  color: hasFP ? deltaColor(level.delta) : 'transparent',
                  backgroundColor: hasFP ? deltaBg(level.delta, maxDelta) : 'transparent',
                  fontSize: '10px',
                  fontWeight: 600,
                }}
              >
                {hasFP ? formatQty(level.delta) : ''}
              </div>

              {/* VOLUME con barra */}
              <div className="relative flex items-center justify-center" style={{ minHeight: '18px' }}>
                <div
                  style={{
                    position: 'absolute',
                    left: '50%',
                    top: 0,
                    bottom: 0,
                    transform: 'translateX(-50%)',
                    width: hasVol ? `${Math.min((level.volume / maxVol) * 100, 100)}%` : '0%',
                    backgroundColor: volBarBg(level.volume, maxVol),
                    borderRadius: '2px',
                  }}
                />
                <span
                  className="relative z-10"
                  style={{
                    color: hasVol ? '#9ca3af' : 'transparent',
                    fontSize: '10px',
                    fontWeight: 600,
                  }}
                >
                  {hasVol ? formatQty(level.volume) : ''}
                </span>
              </div>
            </div>
          )
        })}

        {/* ── CURRENT PRICE ROW ── */}
        <div
          ref={priceRowRef}
          className="grid font-mono font-bold flex-shrink-0 items-center"
          style={{
            gridTemplateColumns: gridCols,
            backgroundColor: '#1a2744',
            borderTop: '2px solid #3b82f6',
            borderBottom: '2px solid #3b82f6',
            minHeight: '26px',
            padding: '0 4px',
          }}
        >
          <div className="text-right pr-1" style={{ color: '#64748b', fontSize: '9px' }}>BID</div>
          <div />
          <div className="text-center" style={{ color: '#f59e0b', fontSize: '12px' }}>
            {currentPrice ? formatNumber(currentPrice, 2) : '—'}
          </div>
          <div />
          <div className="text-left pl-1" style={{ color: '#64748b', fontSize: '9px' }}>ASK</div>
          <div />
          <div />
        </div>

        {/* ── BIDS (below price, high→low) ── */}
        {bidLevels.map((level) => {
          const pct = ((level.bid_qty || 0) / maxBidQty) * 100
          const hasPassive = (level.bid_qty || 0) > 0
          const hasFP = level.buys > 0 || level.sells > 0
          const hasVol = level.volume > 0
          return (
            <div
              key={`bid-${level.price}`}
              className="grid font-mono items-center"
              style={{
                gridTemplateColumns: gridCols,
                borderBottom: '1px solid #0d1520',
                minHeight: '20px',
                padding: '0 4px',
              }}
            >
              {/* BIDS qty with bar */}
              <div className="relative flex items-center justify-end pr-1" style={{ minHeight: '18px' }}>
                <div
                  style={{
                    position: 'absolute', right: 0, top: 0, bottom: 0,
                    width: `${pct}%`,
                    backgroundColor: hasPassive ? 'rgba(29, 140, 225, 0.22)' : 'transparent',
                    borderRight: hasPassive ? '2px solid rgba(29, 140, 225, 0.5)' : 'none',
                  }}
                />
                <span className="relative z-10" style={{ color: '#3b82f6', fontSize: '10px', fontWeight: 600 }}>
                  {hasPassive ? formatQty(level.bid_qty) : ''}
                </span>
              </div>

              {/* BUYS */}
              <div
                className="text-center"
                style={{
                  color: level.buys > 0 ? '#4ade80' : 'transparent',
                  backgroundColor: fpCellBg(level.buys, maxBuys, true),
                  fontSize: '10px',
                  fontWeight: 600,
                }}
              >
                {level.buys > 0 ? formatQty(level.buys) : ''}
              </div>

              {/* PRICE */}
              <div className="text-center text-xs" style={{ color: '#475569', fontWeight: 500 }}>
                {formatPriceLevel(level.price)}
              </div>

              {/* SELLS */}
              <div
                className="text-center"
                style={{
                  color: level.sells > 0 ? '#f87171' : 'transparent',
                  backgroundColor: fpCellBg(level.sells, maxSells, false),
                  fontSize: '10px',
                  fontWeight: 600,
                }}
              >
                {level.sells > 0 ? formatQty(level.sells) : ''}
              </div>

              {/* ASKS — empty for bids side */}
              <div />

              {/* DELTA */}
              <div
                className="text-center"
                style={{
                  color: hasFP ? deltaColor(level.delta) : 'transparent',
                  backgroundColor: hasFP ? deltaBg(level.delta, maxDelta) : 'transparent',
                  fontSize: '10px',
                  fontWeight: 600,
                }}
              >
                {hasFP ? formatQty(level.delta) : ''}
              </div>

              {/* VOLUME con barra */}
              <div className="relative flex items-center justify-center" style={{ minHeight: '18px' }}>
                <div
                  style={{
                    position: 'absolute',
                    left: '50%',
                    top: 0,
                    bottom: 0,
                    transform: 'translateX(-50%)',
                    width: hasVol ? `${Math.min((level.volume / maxVol) * 100, 100)}%` : '0%',
                    backgroundColor: volBarBg(level.volume, maxVol),
                    borderRadius: '2px',
                  }}
                />
                <span
                  className="relative z-10"
                  style={{
                    color: hasVol ? '#9ca3af' : 'transparent',
                    fontSize: '10px',
                    fontWeight: 600,
                  }}
                >
                  {hasVol ? formatQty(level.volume) : ''}
                </span>
              </div>
            </div>
          )
        })}
      </div>

      {/* Footer totals */}
      <div
        className="px-3 py-1.5 font-mono text-xs flex-shrink-0 flex justify-between items-center"
        style={{ borderTop: '1px solid #1e293b', color: '#94a3b8' }}
      >
        <span style={{ color: '#3b82f6' }}>Bid: {formatQty(dom.bid_total)}</span>
        <span style={{ color: '#475569' }}>
          Ratio: {dom.ratio != null ? formatNumber(dom.ratio, 2) : '—'}
          {dom.footprint_start && (
            <span style={{ marginLeft: 8, color: '#334155' }}>
              · {formatElapsed(dom.footprint_start, now)}
            </span>
          )}
        </span>
        <span style={{ color: '#f43f5e' }}>Ask: {formatQty(dom.ask_total)}</span>
      </div>
    </div>
  )
}
