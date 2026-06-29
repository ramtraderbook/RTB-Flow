import { useEffect, useCallback, useRef, useState } from 'react'
import { formatNumber } from '../utils/format'
import useStore from '../hooks/useStore'

// ── Constantes visuales ────────────────────────────────────────────────────
const BG          = '#111827'
const BG_HEADER   = '#0d1117'
const BORDER      = '#1e293b'
const TEXT        = '#e2e8f0'
const TEXT_DIM    = '#94a3b8'
const GREEN       = '#22c55e'
const RED         = '#ef4444'
const PIVOT_COLOR = '#f59e0b'

// Verde para "added", rojo para "subtracted" — color absoluto, no por lado del libro
const ADDED_COLOR     = '#22c55e'
const ADDED_BAR_BG    = 'rgba(34,197,94,0.20)'
const SUBTRACTED_COLOR     = '#ef4444'
const SUBTRACTED_BAR_BG    = 'rgba(239,68,68,0.20)'

const WINDOWS = ['1h', '4h', '12h', '1D']
const BUCKETS = [100, 250]

const LS_WINDOW_KEY = 'rtbflow_orderbook_changes_window'
const LS_BUCKET_KEY = 'rtbflow_orderbook_changes_bucket'

const API_BASE  = '/api/dom/orderbook-changes'
const POLL_INTERVAL_MS = 30000  // alineado con cache TTL backend

// ── Helpers ────────────────────────────────────────────────────────────────

function formatPrice(price) {
  return formatNumber(price, 0)
}

function formatDuration(seconds) {
  if (!seconds || seconds < 0) return '0s'
  const s = Math.floor(seconds)
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m`
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  return m > 0 ? `${h}h ${m}m` : `${h}h`
}

function formatQty(qty) {
  if (qty == null || qty === 0) return ''
  const abs = Math.abs(qty)
  if (abs >= 1000) return formatNumber(qty, 0)
  if (abs >= 100)  return formatNumber(qty, 0)
  if (abs >= 10)   return formatNumber(qty, 1)
  return formatNumber(qty, 2)
}

// ── Fila ───────────────────────────────────────────────────────────────────

function ChangeRow({ row, side, maxActivity }) {
  const { price, added, subtracted } = row
  const addedPct = maxActivity > 0 ? Math.min(100, (added / maxActivity) * 100) : 0
  const subPct   = maxActivity > 0 ? Math.min(100, (subtracted / maxActivity) * 100) : 0

  return (
    <tr>
      {/* Price */}
      <td style={{
        color: TEXT_DIM,
        fontFamily: 'monospace',
        fontSize: '10px',
        padding: '2px 4px',
        textAlign: 'left',
        whiteSpace: 'nowrap',
        borderBottom: `1px solid ${BORDER}`,
      }}>
        {formatPrice(price)}
      </td>

      {/* Added — barra a la izquierda con texto a la derecha */}
      <td style={{
        padding: '0',
        position: 'relative',
        borderBottom: `1px solid ${BORDER}`,
        height: 18,
      }}>
        {added > 0 && (
          <div style={{
            position: 'absolute',
            right: 0,
            top: 1,
            bottom: 1,
            width: `${addedPct}%`,
            background: ADDED_BAR_BG,
          }} />
        )}
        <div style={{
          position: 'relative',
          color: added > 0 ? ADDED_COLOR : TEXT_DIM,
          fontFamily: 'monospace',
          fontSize: '10px',
          padding: '2px 6px',
          textAlign: 'right',
          fontWeight: added > 0 ? 600 : 400,
        }}>
          {added > 0 ? `${formatQty(added)} +` : ''}
        </div>
      </td>

      {/* Subtracted — barra a la izquierda con texto a la izquierda */}
      <td style={{
        padding: '0',
        position: 'relative',
        borderBottom: `1px solid ${BORDER}`,
        height: 18,
      }}>
        {subtracted > 0 && (
          <div style={{
            position: 'absolute',
            left: 0,
            top: 1,
            bottom: 1,
            width: `${subPct}%`,
            background: SUBTRACTED_BAR_BG,
          }} />
        )}
        <div style={{
          position: 'relative',
          color: subtracted > 0 ? SUBTRACTED_COLOR : TEXT_DIM,
          fontFamily: 'monospace',
          fontSize: '10px',
          padding: '2px 6px',
          textAlign: 'left',
          fontWeight: subtracted > 0 ? 600 : 400,
        }}>
          {subtracted > 0 ? `- ${formatQty(subtracted)}` : ''}
        </div>
      </td>
    </tr>
  )
}

const PivotRow = ({ price, pivotRef }) => (
  <tr ref={pivotRef} style={{ background: 'rgba(245,158,11,0.12)', borderTop: `1px solid ${PIVOT_COLOR}`, borderBottom: `1px solid ${PIVOT_COLOR}` }}>
    <td colSpan={3} style={{
      color: PIVOT_COLOR,
      fontFamily: 'monospace',
      fontSize: '10px',
      padding: '2px 4px',
      textAlign: 'center',
      fontWeight: 700,
    }}>
      ${formatPrice(price)} ← actual
    </td>
  </tr>
)

function SideHeader({ side }) {
  const color = side === 'bid' ? GREEN : RED
  const label = side === 'bid' ? 'BID' : 'ASK'
  return (
    <tr style={{ background: BG_HEADER }}>
      <th style={{
        color,
        fontSize: '9px',
        fontWeight: 700,
        padding: '3px 4px',
        textAlign: 'left',
        letterSpacing: '0.08em',
        borderBottom: `1px solid ${BORDER}`,
      }}>
        {label}
      </th>
      <th style={{
        color: TEXT_DIM,
        fontSize: '9px',
        fontWeight: 500,
        padding: '3px 4px',
        textAlign: 'right',
        letterSpacing: '0.05em',
        textTransform: 'uppercase',
        borderBottom: `1px solid ${BORDER}`,
      }}>
        ADDED
      </th>
      <th style={{
        color: TEXT_DIM,
        fontSize: '9px',
        fontWeight: 500,
        padding: '3px 4px',
        textAlign: 'left',
        letterSpacing: '0.05em',
        textTransform: 'uppercase',
        borderBottom: `1px solid ${BORDER}`,
      }}>
        SUBTRACTED
      </th>
    </tr>
  )
}

// ── Componente principal ───────────────────────────────────────────────────

export default function OrderBookChangesTable() {
  const connected = useStore((s) => s.connected)

  const [window, setWindow] = useState(() => {
    const stored = localStorage.getItem(LS_WINDOW_KEY)
    return WINDOWS.includes(stored) ? stored : '1h'
  })
  const [bucket, setBucket] = useState(() => {
    const stored = parseInt(localStorage.getItem(LS_BUCKET_KEY), 10)
    return BUCKETS.includes(stored) ? stored : 100
  })

  const [data, setData] = useState({
    asks: [],
    bids: [],
    currentPrice: 0,
    snapshotCount: 0,
    totalSnapshotsInWindow: 0,
    effectiveWindowSeconds: 0,
    hasGaps: false,
    windowPct: 0,
  })
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(null)
  const fetchCtrlRef = useRef(null)
  const pollTimerRef = useRef(null)
  const scrollRef = useRef(null)
  const pivotRef = useRef(null)
  const hasAutoCenteredRef = useRef(false)

  const centerOnPrice = useCallback(() => {
    if (pivotRef.current && scrollRef.current) {
      const container = scrollRef.current
      const row = pivotRef.current
      const scrollTarget = row.offsetTop - container.clientHeight / 2 + row.clientHeight / 2
      container.scrollTop = scrollTarget
    }
  }, [])

  const fetchData = useCallback(async (w, b) => {
    if (fetchCtrlRef.current) fetchCtrlRef.current.abort()
    const ctrl = new AbortController()
    fetchCtrlRef.current = ctrl

    setLoading(true)
    setError(null)
    try {
      const res = await fetch(`${API_BASE}?window=${w}&bucket=${b}`, { signal: ctrl.signal })
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}`)
      }
      const json = await res.json()
      setData({
        asks: json.asks ?? [],
        bids: json.bids ?? [],
        currentPrice: json.current_price ?? 0,
        snapshotCount: json.snapshot_count ?? 0,
        totalSnapshotsInWindow: json.total_snapshots_in_window ?? 0,
        effectiveWindowSeconds: json.effective_window_seconds ?? 0,
        hasGaps: json.has_gaps ?? false,
        windowPct: json.window_pct ?? 0,
      })
    } catch (err) {
      if (err.name !== 'AbortError') {
        console.warn('[OrderBookChanges] fetch error:', err)
        setError(err.message || 'fetch error')
      }
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchData(window, bucket)
    pollTimerRef.current = setInterval(() => fetchData(window, bucket), POLL_INTERVAL_MS)
    return () => {
      if (fetchCtrlRef.current) fetchCtrlRef.current.abort()
      if (pollTimerRef.current) clearInterval(pollTimerRef.current)
    }
  }, [window, bucket, fetchData])

  // Reset auto-center flag al cambiar window o bucket
  useEffect(() => {
    hasAutoCenteredRef.current = false
  }, [window, bucket])

  // Auto-centrar UNA SOLA VEZ al recibir el primer batch de datos para la combinación actual.
  // Evita interrumpir el scroll del usuario en cada poll de 30s.
  useEffect(() => {
    if (hasAutoCenteredRef.current) return
    if (data.currentPrice > 0 && (data.asks.length > 0 || data.bids.length > 0)) {
      const id = requestAnimationFrame(() => centerOnPrice())
      hasAutoCenteredRef.current = true
      return () => cancelAnimationFrame(id)
    }
  }, [data.currentPrice, data.asks.length, data.bids.length, centerOnPrice])

  const handleWindow = (w) => {
    if (w === window) return
    setWindow(w)
    localStorage.setItem(LS_WINDOW_KEY, w)
  }
  const handleBucket = (b) => {
    if (b === bucket) return
    setBucket(b)
    localStorage.setItem(LS_BUCKET_KEY, String(b))
  }

  // Ordenamiento: asks (mayor a menor por precio), bids (mayor a menor por precio)
  const sortedAsks = [...(data.asks || [])].sort((a, b) => b.price - a.price)
  const sortedBids = [...(data.bids || [])].sort((a, b) => b.price - a.price)

  // Escala visual: max activity de todos los rows para que las barras sean comparables
  const allRows = [...sortedAsks, ...sortedBids]
  const maxActivity = allRows.reduce((m, r) => Math.max(m, r.added, r.subtracted), 0)

  const hasData = sortedAsks.length > 0 || sortedBids.length > 0

  // ¿La ventana efectiva es notablemente menor a la solicitada?
  // Solicitada en segundos según el TF seleccionado.
  const requestedSecondsMap = { '1h': 3600, '4h': 14400, '12h': 43200, '1D': 86400 }
  const requestedSeconds = requestedSecondsMap[window] || 3600
  // Mostrar aviso si la ventana efectiva cubre menos del 80% de la solicitada
  const showWindowWarning = data.hasGaps && data.effectiveWindowSeconds < requestedSeconds * 0.8

  return (
    <div style={{ display: 'flex', flexDirection: 'column', height: '100%', opacity: connected ? 1 : 0.55, transition: 'opacity 0.3s ease' }}>
      {/* Selector de window y bucket */}
      <div style={{
        padding: '4px 8px',
        borderBottom: `1px solid ${BORDER}`,
        background: BG_HEADER,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'flex-end',
        gap: '8px',
        flexShrink: 0,
      }}>
        {/* Stale/disconnected indicator */}
        {!connected && (
          <span style={{ color: PIVOT_COLOR, fontSize: '9px', fontWeight: 600, marginRight: 'auto' }}>
            Reconectando…
          </span>
        )}

        {/* Center on price */}
        <button
          onClick={centerOnPrice}
          title="Centrar en precio actual"
          style={{
            background:    'transparent',
            color:         TEXT_DIM,
            border:        `1px solid ${BORDER}`,
            borderRadius:  '3px',
            padding:       '1px 5px',
            fontSize:      '10px',
            cursor:        'pointer',
            lineHeight:    '1.5',
            marginRight:   '4px',
          }}
        >
          ⊕
        </button>

        {/* Window */}
        <div style={{ display: 'flex', gap: '2px' }}>
          {WINDOWS.map((w) => (
            <button
              key={w}
              onClick={() => handleWindow(w)}
              title={`Ventana ${w}`}
              style={{
                background:    w === window ? '#1e3a5f' : 'transparent',
                color:         w === window ? '#60a5fa' : TEXT_DIM,
                border:        `1px solid ${w === window ? '#3b82f6' : BORDER}`,
                borderRadius:  '3px',
                padding:       '1px 5px',
                fontSize:      '9px',
                fontWeight:    w === window ? 700 : 400,
                cursor:        'pointer',
                lineHeight:    '1.5',
              }}
            >
              {w}
            </button>
          ))}
        </div>

        {/* Bucket */}
        <div style={{ display: 'flex', gap: '2px' }}>
          {BUCKETS.map((b) => (
            <button
              key={b}
              onClick={() => handleBucket(b)}
              title={`Bucket $${b}`}
              style={{
                background:    b === bucket ? '#1e3a5f' : 'transparent',
                color:         b === bucket ? '#60a5fa' : TEXT_DIM,
                border:        `1px solid ${b === bucket ? '#3b82f6' : BORDER}`,
                borderRadius:  '3px',
                padding:       '1px 5px',
                fontSize:      '9px',
                fontWeight:    b === bucket ? 700 : 400,
                cursor:        'pointer',
                lineHeight:    '1.5',
              }}
            >
              ${b}
            </button>
          ))}
        </div>
      </div>

      {/* Aviso de gaps de grabación — solo si la ventana efectiva << solicitada */}
      {showWindowWarning && (
        <div style={{
          padding: '3px 8px',
          background: 'rgba(245,158,11,0.08)',
          borderBottom: `1px solid ${BORDER}`,
          color: PIVOT_COLOR,
          fontSize: '9px',
          fontFamily: 'monospace',
          letterSpacing: '0.03em',
          textAlign: 'center',
          flexShrink: 0,
        }} title="El recorder tiene huecos temporales — solo se usa el segmento continuo más reciente para evitar artefactos.">
          ⚠ {window} solicitado · {formatDuration(data.effectiveWindowSeconds)} efectivo (gaps detectados)
        </div>
      )}

      {/* Cuerpo */}
      <div ref={scrollRef} style={{ flex: 1, overflowY: 'auto', overflowX: 'hidden', background: BG }}>
        {!hasData && !loading && (
          <div style={{ color: TEXT_DIM, fontSize: '10px', padding: '12px 8px', textAlign: 'center', fontStyle: 'italic' }}>
            {error ? `Error: ${error}` : (data.snapshotCount < 2
              ? `Sin datos suficientes — ${data.snapshotCount} snapshot${data.snapshotCount === 1 ? '' : 's'} continuo${data.snapshotCount === 1 ? '' : 's'} en ventana (total ${data.totalSnapshotsInWindow})`
              : 'Sin cambios netos significativos en la ventana')}
          </div>
        )}
        {hasData && (
          <table style={{ width: '100%', borderCollapse: 'collapse', tableLayout: 'fixed' }}>
            <colgroup>
              <col style={{ width: '24%' }} />
              <col style={{ width: '38%' }} />
              <col style={{ width: '38%' }} />
            </colgroup>

            {/* ASKS — arriba */}
            <thead>
              <SideHeader side="ask" />
            </thead>
            <tbody>
              {sortedAsks.length === 0 ? (
                <tr>
                  <td colSpan={3} style={{ color: TEXT_DIM, fontSize: '10px', padding: '4px', textAlign: 'center', fontStyle: 'italic' }}>
                    Sin cambios ask
                  </td>
                </tr>
              ) : (
                sortedAsks.map((row, i) => (
                  <ChangeRow key={`ask-${row.price}-${i}`} row={row} side="ask" maxActivity={maxActivity} />
                ))
              )}
            </tbody>

            {/* Pivot — precio actual */}
            <tbody>
              {data.currentPrice > 0 && <PivotRow price={data.currentPrice} pivotRef={pivotRef} />}
            </tbody>

            {/* BIDS — abajo */}
            <tbody>
              <SideHeader side="bid" />
              {sortedBids.length === 0 ? (
                <tr>
                  <td colSpan={3} style={{ color: TEXT_DIM, fontSize: '10px', padding: '4px', textAlign: 'center', fontStyle: 'italic' }}>
                    Sin cambios bid
                  </td>
                </tr>
              ) : (
                sortedBids.map((row, i) => (
                  <ChangeRow key={`bid-${row.price}-${i}`} row={row} side="bid" maxActivity={maxActivity} />
                ))
              )}
            </tbody>
          </table>
        )}
      </div>
    </div>
  )
}
