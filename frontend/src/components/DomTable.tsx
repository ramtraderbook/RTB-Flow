import { useMemo, useRef, useEffect, useState, useCallback } from 'react'
import useStore from '../hooks/useStore'
import { formatPriceLevel, formatNumber } from '../utils/format'

// ── Presets de agrupación ──────────────────────────────────────────
const GROUP_PRESETS = [10, 25, 50, 100, 250, 500, 1000]
const DEFAULT_GROUP = 10  // Debe coincidir con DOM_BASE_GROUP del backend ($10)
const DOM_RENDER_THROTTLE_MS = 750

// ── Persistencia (localStorage) ────────────────────────────────────
const LS_GROUP_KEY = 'rtbflow_dom_group'
const LS_FOLLOW_KEY = 'rtbflow_dom_follow'

// Colores semánticos (hex) reutilizados para las barras acumuladas / imbalance
const BID_HEX = '#3b82f6'  // blue
const ASK_HEX = '#f43f5e'  // rose

/**
 * Lee y valida el group preset persistido. Válido = un preset conocido o un
 * entero custom en 1..10000. Fallback a DEFAULT_GROUP.
 */
function loadPersistedGroup(): number {
  try {
    const stored = parseInt(localStorage.getItem(LS_GROUP_KEY) || '', 10)
    if (Number.isInteger(stored) && stored >= 1 && stored <= 10000) return stored
  } catch {
    // localStorage no disponible (SSR / modo privado) → default
  }
  return DEFAULT_GROUP
}

function loadPersistedFollow(): boolean {
  try {
    return localStorage.getItem(LS_FOLLOW_KEY) === 'true'
  } catch {
    return false
  }
}

/**
 * PURA: dado un array de cantidades ordenado desde el top-of-book hacia afuera,
 * devuelve las sumas acumuladas en ese mismo orden y el máximo (= última suma,
 * ya que es monótona no-decreciente para cantidades no-negativas).
 */
export function computeCumulative(qtys: Array<number | null | undefined>): { cumulative: number[]; max: number } {
  const cumulative: number[] = []
  let running = 0
  let max = 0
  for (const q of qtys) {
    running += q || 0
    cumulative.push(running)
    if (running > max) max = running
  }
  return { cumulative, max }
}

// ── Helpers ────────────────────────────────────────────────────────
function formatQty(val: number | null | undefined) {
  if (!val || val === 0) return ''
  if (val >= 1000) return `${formatNumber(val / 1000, 1)}K`
  if (val >= 100) return formatNumber(val, 0)
  if (val >= 10) return formatNumber(val, 1)
  return formatNumber(val, 2)
}

function formatElapsed(footprintStart: number | null | undefined, now: number) {
  if (!footprintStart) return ''
  const secs = Math.max(0, now - Math.floor(footprintStart))
  const h = Math.floor(secs / 3600)
  const m = Math.floor((secs % 3600) / 60)
  if (h > 0) return `${h}h ${m}m`
  return `${m}m`
}

// Helper para barra de volumen (color gris neutro)
function volBarBg(volume: number | null | undefined, maxVol: number | null | undefined) {
  if (!volume || !maxVol || volume === 0) return 'transparent'
  const intensity = Math.min(volume / maxVol, 1) * 0.35
  return `rgba(148, 163, 184, ${intensity})`  // gray-400 con opacidad
}

/**
 * Agrupa niveles crudos del backend en buckets del tamaño indicado.
 * También reagrupa footprint data (buys/sells por nivel).
 */
function groupRawLevels(rawBids: any, rawAsks: any, footprint: Record<string, any> | null | undefined, groupSize: number, currentPrice: number, maxLevels = 40) {
  if (!currentPrice) return { askLevels: [], bidLevels: [] }

  const gs = groupSize
  const currentBucket = Math.floor(currentPrice / gs) * gs

  // Agrupar asks en buckets
  const askBuckets: Record<number, number> = {}
  for (const [price, qty] of rawAsks) {
    const key = Math.floor(price / gs) * gs
    askBuckets[key] = (askBuckets[key] || 0) + qty
  }

  // Agrupar bids en buckets
  const bidBuckets: Record<number, number> = {}
  for (const [price, qty] of rawBids) {
    const key = Math.floor(price / gs) * gs
    bidBuckets[key] = (bidBuckets[key] || 0) + qty
  }

  // Agrupar footprint en buckets
  const fpBuckets: Record<number, { buys: number; sells: number }> = {}  // key → {buys, sells}
  if (footprint) {
    for (const [priceStr, [buys, sells]] of Object.entries(footprint) as [string, [number, number]][]) {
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
  return 'var(--color-text-muted)'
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
  // FIX C1: real server-computed spread (indicators.depth.dom_spread), same
  // selector shape OBDepthTable.tsx uses (`s.indicators?.depth`). The
  // bucket-derived `bestAsk - bestBid` below was misleading: dom.bids/asks
  // are ALREADY bucketed to $10 (backend/engine/dom.py DOM_BASE_GROUP), so
  // that arithmetic rendered ~$0-10 for a true sub-dollar BTC spread.
  const domSpread = useStore((s) => s.indicators?.depth?.dom_spread ?? null)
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

  const [groupSize, setGroupSize] = useState(loadPersistedGroup)
  const [customInput, setCustomInput] = useState('')
  const [showCustom, setShowCustom] = useState(false)
  const [follow, setFollow] = useState(loadPersistedFollow)
  const [now, setNow] = useState(() => Math.floor(Date.now() / 1000))

  // Persiste el group preset (preset o custom) en localStorage.
  const applyGroup = useCallback((val: number) => {
    setGroupSize(val)
    try {
      localStorage.setItem(LS_GROUP_KEY, String(val))
    } catch {
      // ignore
    }
  }, [])

  const toggleFollow = useCallback(() => {
    setFollow((prev) => {
      const next = !prev
      try {
        localStorage.setItem(LS_FOLLOW_KEY, String(next))
      } catch {
        // ignore
      }
      return next
    })
  }, [])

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

  // Reagrupar en el frontend según el groupSize seleccionado + derivar
  // cumulativos (staircase), top-of-book y spread — todo en un solo memo.
  const {
    askLevels,
    bidLevels,
    maxBidCum,
    maxAskCum,
  } = useMemo(() => {
    const grouped = groupRawLevels(dom.bids || [], dom.asks || [], dom.footprint || {}, groupSize, currentPrice)
    const { askLevels, bidLevels } = grouped

    // Cumulative bids: display order (high→low precio) YA es top-of-book→afuera.
    const bidCum = computeCumulative(bidLevels.map((l) => l.bid_qty))
    bidLevels.forEach((l, i) => { (l as any).cum = bidCum.cumulative[i] || 0 })

    // Cumulative asks: display order es high→low precio, así que el top-of-book
    // (menor precio) está al final. Acumulamos desde el final hacia el inicio.
    const askTopFirst = askLevels.map((l) => l.ask_qty).reverse()
    const askCum = computeCumulative(askTopFirst)
    const askCumDisplay = askCum.cumulative.slice().reverse()
    askLevels.forEach((l, i) => { (l as any).cum = askCumDisplay[i] || 0 })

    return {
      askLevels,
      bidLevels,
      maxBidCum: bidCum.max,
      maxAskCum: askCum.max,
    }
  }, [dom, groupSize, currentPrice])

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

  // Follow-price: cuando está ON, re-centra si el precio se salió de la vista.
  // Cuando está OFF, no toca el scroll (respeta el scroll manual del usuario).
  useEffect(() => {
    if (!follow) return
    const container = scrollRef.current
    const row = priceRowRef.current
    if (!container || !row) return
    const rowTop = row.offsetTop
    const viewTop = container.scrollTop
    const viewBottom = viewTop + container.clientHeight
    if (rowTop < viewTop + 20 || rowTop + row.clientHeight > viewBottom - 20) {
      centerOnPrice()
    }
  }, [currentPrice, follow, askLevels.length, centerOnPrice])

  const handleCustomSubmit = useCallback(() => {
    const val = parseInt(customInput, 10)
    if (val && val >= 1 && val <= 10000) {
      applyGroup(val)
      setShowCustom(false)
      setCustomInput('')
    }
  }, [customInput, applyGroup])

  // ── Grid template ─────────────────────────────────────────────────
  // BIDS | BUYS | PRICE | SELLS | ASKS | DELTA | VOL
  // Aumentado para que quepan los datos completos
  const gridCols = '60px 48px 100px 48px 60px 55px 75px'

  if (!hasData) {
    return (
      <div className={`rounded flex flex-col h-full border border-border bg-panel transition-opacity duration-300 ${connected ? '' : 'opacity-[0.55]'}`}>
        <div className="px-4 py-2 flex items-center gap-2 border-b border-border">
          <div className="w-1 h-4 rounded bg-positive" />
          <span className="text-sm font-semibold tracking-widest text-fg-dim">DOM</span>
          {!connected && (
            <span className="text-warning text-[9px] font-semibold">Reconectando…</span>
          )}
        </div>
        <div className="flex-1 flex items-center justify-center text-sm text-fg-muted">
          Esperando datos del DOM...
        </div>
      </div>
    )
  }

  return (
    <div className={`rounded flex flex-col h-full border border-border bg-panel-alt transition-opacity duration-300 ${connected ? '' : 'opacity-[0.55]'}`}>
      {/* Header with group size selector */}
      <div className="px-2 py-1.5 flex items-center gap-1 flex-shrink-0 flex-wrap border-b border-border">
        <div className="w-1 h-4 rounded bg-positive" />
        <span className="text-xs font-semibold tracking-widest text-fg-dim">DOM</span>
        {!connected && (
          <span className="text-warning text-[9px] font-semibold">Reconectando…</span>
        )}

        <div className="flex items-center gap-0.5 ml-auto">
          <button
            onClick={centerOnPrice}
            className="px-1 py-0.5 rounded transition-colors"
            style={{
              backgroundColor: 'transparent',
              color: 'var(--color-text-secondary)',
              border: '1px solid var(--color-border)',
              cursor: 'pointer',
              fontSize: '10px',
              fontFamily: 'monospace',
            }}
            title="Centrar en precio actual"
          >
            ⊕
          </button>
          <button
            onClick={toggleFollow}
            aria-pressed={follow}
            className="px-1 py-0.5 rounded transition-colors"
            style={{
              backgroundColor: follow ? 'var(--color-primary-wash)' : 'transparent',
              color: follow ? 'var(--color-text)' : 'var(--color-text-muted)',
              border: `1px solid ${follow ? 'var(--color-primary)' : 'var(--color-border)'}`,
              cursor: 'pointer',
              fontSize: '10px',
              fontFamily: 'monospace',
              marginRight: '4px',
            }}
            title={follow ? 'Seguir precio: ON' : 'Seguir precio: OFF'}
          >
            ⭙
          </button>
          {GROUP_PRESETS.map((preset) => (
            <button
              key={preset}
              onClick={() => { applyGroup(preset); setShowCustom(false) }}
              className="px-1 py-0.5 rounded transition-colors"
              style={{
                backgroundColor: groupSize === preset && !showCustom ? 'var(--color-primary-wash)' : 'transparent',
                color: groupSize === preset && !showCustom ? 'var(--color-text)' : 'var(--color-text-muted)',
                border: `1px solid ${groupSize === preset && !showCustom ? 'var(--color-primary)' : 'var(--color-border)'}`,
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
                  backgroundColor: 'var(--color-panel-alt)', color: 'var(--color-text)',
                  border: '1px solid var(--color-primary)', outline: 'none',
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
                backgroundColor: !GROUP_PRESETS.includes(groupSize) ? 'var(--color-primary-wash)' : 'transparent',
                color: !GROUP_PRESETS.includes(groupSize) ? 'var(--color-text)' : 'var(--color-text-muted)',
                border: `1px solid ${!GROUP_PRESETS.includes(groupSize) ? 'var(--color-primary)' : 'var(--color-border)'}`,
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
          borderBottom: '1px solid var(--color-border)',
          padding: '3px 4px',
          color: 'var(--color-text-muted)',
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
        <span className="text-center" style={{ color: 'var(--color-text-muted)' }}>DELTA</span>
        <span className="text-center" style={{ color: 'var(--color-text-muted)' }}>VOL</span>
      </div>

      {/* Scrollable table */}
      <div ref={scrollRef} className="overflow-y-auto flex-1">

        {/* ── ASKS (above price, high→low) ── */}
        {askLevels.map((level, idx) => {
          const pct = ((level.ask_qty || 0) / maxAskQty) * 100
          const cum = (level as any).cum || 0
          const cumPct = maxAskCum > 0 ? Math.min((cum / maxAskCum) * 100, 100) : 0
          const hasPassive = (level.ask_qty || 0) > 0
          const hasFP = level.buys > 0 || level.sells > 0
          const hasVol = level.volume > 0
          // FIX W1: positional highlight — the INNERMOST ask row (lowest-priced
          // ask shown, i.e. last in this high→low sorted list) is by
          // construction the top-of-book bucket. No dependency on matching a
          // raw price bucket (which could vanish when both sides shared the
          // current-price bucket at coarse groupings).
          const isBest = idx === askLevels.length - 1
          const contribPct = dom.ask_total > 0 ? ((level.ask_qty || 0) / dom.ask_total) * 100 : 0
          const rowTitle = hasPassive
            ? `Ask ${formatPriceLevel(level.price)} · Contribución: ${formatNumber(contribPct, 1)}% · Profundidad acum.: ${formatQty(cum)} BTC`
            : undefined
          return (
            <div
              key={`ask-${level.price}`}
              className="grid font-mono items-center"
              title={rowTitle}
              style={{
                gridTemplateColumns: gridCols,
                borderBottom: '1px solid var(--color-border-row)',
                // FIX W2: inset box-shadow instead of a layout-affecting
                // border — a real border (even "transparent" at 2px) reserves
                // box-model space and, combined with the bid rows' borderLeft,
                // staggers ask/bid/price-row content by 2px. box-shadow paints
                // without affecting layout.
                boxShadow: isBest ? `inset -3px 0 0 ${ASK_HEX}` : 'none',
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
              <div className="text-center text-xs" style={{ color: 'var(--color-text-muted)', fontWeight: 500 }}>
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
                {/* Cumulative depth staircase (behind per-level bar) */}
                <div
                  style={{
                    position: 'absolute', left: 0, top: 0, bottom: 0,
                    width: `${cumPct}%`,
                    backgroundColor: `rgba(244, 63, 94, 0.12)`,  // ASK_HEX @ 0.12
                  }}
                />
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
                    color: hasVol ? 'var(--color-text-secondary)' : 'transparent',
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
            backgroundColor: 'var(--color-surface-3)',
            borderTop: '2px solid var(--color-border-strong)',
            borderBottom: '2px solid var(--color-border-strong)',
            minHeight: '26px',
            padding: '0 4px',
          }}
        >
          {/* FIX C1: bestBid/bestAsk NUMERIC labels removed — dom.bids/asks
              are already $10-bucketed by the backend (DOM_BASE_GROUP), so a
              precise-looking price here was fake precision. Static "BID"/
              "ASK" labels; the honest top-of-book cue is the row highlight
              (FIX W1) below. */}
          <div className="text-right pr-1" style={{ color: BID_HEX, fontSize: '9px' }}>
            BID
          </div>
          <div />
          <div className="text-center" style={{ color: '#f59e0b', fontSize: '12px' }}>
            {currentPrice ? formatNumber(currentPrice, 2) : '—'}
          </div>
          <div />
          <div className="text-left pl-1" style={{ color: ASK_HEX, fontSize: '9px' }}>
            ASK
          </div>
          <div
            className="text-center"
            style={{ color: 'var(--color-text-secondary)', fontSize: '9px', gridColumn: 'span 2' }}
            title="Spread real (indicators.depth.dom_spread)"
          >
            {domSpread != null && Number.isFinite(domSpread) && domSpread > 0
              ? `Spread $${formatNumber(domSpread, 1)}`
              : '—'}
          </div>
        </div>

        {/* ── BIDS (below price, high→low) ── */}
        {bidLevels.map((level, idx) => {
          const pct = ((level.bid_qty || 0) / maxBidQty) * 100
          const cum = (level as any).cum || 0
          const cumPct = maxBidCum > 0 ? Math.min((cum / maxBidCum) * 100, 100) : 0
          const hasPassive = (level.bid_qty || 0) > 0
          const hasFP = level.buys > 0 || level.sells > 0
          const hasVol = level.volume > 0
          // FIX W1: positional highlight — bidLevels is sorted high→low
          // price, so the INNERMOST bid (highest-priced bid shown, i.e. the
          // first row) is by construction the top-of-book bucket.
          const isBest = idx === 0
          const contribPct = dom.bid_total > 0 ? ((level.bid_qty || 0) / dom.bid_total) * 100 : 0
          const rowTitle = hasPassive
            ? `Bid ${formatPriceLevel(level.price)} · Contribución: ${formatNumber(contribPct, 1)}% · Profundidad acum.: ${formatQty(cum)} BTC`
            : undefined
          return (
            <div
              key={`bid-${level.price}`}
              className="grid font-mono items-center"
              title={rowTitle}
              style={{
                gridTemplateColumns: gridCols,
                borderBottom: '1px solid var(--color-border-row)',
                // FIX W2: inset box-shadow (see ask-row comment above) — no
                // reserved layout space, so bid/ask/price rows stay aligned.
                boxShadow: isBest ? `inset 3px 0 0 ${BID_HEX}` : 'none',
                minHeight: '20px',
                padding: '0 4px',
              }}
            >
              {/* BIDS qty with bar */}
              <div className="relative flex items-center justify-end pr-1" style={{ minHeight: '18px' }}>
                {/* Cumulative depth staircase (behind per-level bar) */}
                <div
                  style={{
                    position: 'absolute', right: 0, top: 0, bottom: 0,
                    width: `${cumPct}%`,
                    backgroundColor: `rgba(59, 130, 246, 0.12)`,  // BID_HEX @ 0.12
                  }}
                />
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
              <div className="text-center text-xs" style={{ color: 'var(--color-text-muted)', fontWeight: 500 }}>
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
                    color: hasVol ? 'var(--color-text-secondary)' : 'transparent',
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
      <div className="flex-shrink-0 border-t border-border">
        {/* Imbalance bar (bid azul vs ask rosa) */}
        {(() => {
          const bt = dom.bid_total || 0
          const at = dom.ask_total || 0
          const total = bt + at
          let bidFrac: number
          if (total > 0) {
            bidFrac = bt / total
          } else if (dom.ratio != null && dom.ratio + 1 !== 0) {
            // Fallback a ratio (bid/ask): bidFrac = ratio / (ratio + 1)
            bidFrac = dom.ratio / (dom.ratio + 1)
          } else {
            bidFrac = 0.5
          }
          const bidPct = Math.max(0, Math.min(100, bidFrac * 100))
          return (
            <div
              className="flex w-full"
              style={{ height: '4px' }}
              title={`Imbalance — Bid ${formatNumber(bidPct, 0)}% / Ask ${formatNumber(100 - bidPct, 0)}%`}
            >
              <div style={{ width: `${bidPct}%`, backgroundColor: BID_HEX }} />
              <div style={{ width: `${100 - bidPct}%`, backgroundColor: ASK_HEX }} />
            </div>
          )
        })()}
        <div className="px-3 py-1.5 font-mono text-xs flex justify-between items-center text-fg-dim">
          <span className="text-dom-bid">Bid: {formatQty(dom.bid_total)}</span>
          <span className="text-fg-muted">
            Ratio: {dom.ratio != null ? formatNumber(dom.ratio, 2) : '—'}
            {dom.footprint_start && (
              <span style={{ marginLeft: 8, color: 'var(--color-text-muted)' }}>
                · {formatElapsed(dom.footprint_start, now)}
              </span>
            )}
          </span>
          <span className="text-dom-ask">Ask: {formatQty(dom.ask_total)}</span>
        </div>
      </div>
    </div>
  )
}
