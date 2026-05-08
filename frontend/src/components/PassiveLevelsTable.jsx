import { useEffect, useCallback, useRef } from 'react'
import usePassiveLevelsStore from '../stores/passiveLevelsStore'
import { formatNumber } from '../utils/format'

// ── Constantes visuales ────────────────────────────────────────────────────
const BG           = '#111827'
const BG_HEADER    = '#0d1117'
const BORDER       = '#1e293b'
const TEXT         = '#e2e8f0'
const TEXT_DIM     = '#94a3b8'
const GREEN        = '#22c55e'
const RED          = '#ef4444'
const PIVOT_COLOR  = '#f59e0b'

const PRESET_CONFIG = {
  TIGHT:  { label: 'TIGHT',  desc: '±2,5%' },
  MEDIUM: { label: 'MEDIUM', desc: '±5%'   },
  WIDE:   { label: 'WIDE',   desc: '±10%'  },
}

const PRESETS = ['TIGHT', 'MEDIUM', 'WIDE']
const LS_KEY  = 'rtbflow_passive_levels_preset'
const API_BASE = '/api/dom/passive-levels'

// ── Helpers ────────────────────────────────────────────────────────────────

function rowBg(zscore) {
  if (zscore >= 4.0) return 'rgba(239,68,68,0.28)'
  if (zscore >= 3.0) return 'rgba(249,115,22,0.22)'
  if (zscore >= 2.0) return 'rgba(245,158,11,0.18)'
  return 'transparent'
}

/**
 * Formatea segundos de persistencia según las reglas del design:
 * <60s   → Xs
 * <3600s → Xm
 * <86400s→ Xh Xm (omite 0m)
 * >=86400 → Xd Xh (omite 0h)
 */
function formatPersistence(seconds) {
  if (!seconds || seconds < 0) return '<1s'
  const s = Math.floor(seconds)
  if (s < 60)    return `${s}s`
  if (s < 3600) {
    const m = Math.floor(s / 60)
    return `${m}m`
  }
  if (s < 86400) {
    const h = Math.floor(s / 3600)
    const m = Math.floor((s % 3600) / 60)
    return m > 0 ? `${h}h ${m}m` : `${h}h`
  }
  const d = Math.floor(s / 86400)
  const h = Math.floor((s % 86400) / 3600)
  return h > 0 ? `${d}d ${h}h` : `${d}d`
}

function formatZScore(z) {
  return formatNumber(z, 1) + 'σ'
}

function formatPrice(price) {
  return '$' + formatNumber(price, 0)
}

function formatQty(qty) {
  // 4 decimales para BTC — formato europeo incluido en formatNumber
  return formatNumber(qty, 4) + ' BTC'
}

// ── Fila de nivel ──────────────────────────────────────────────────────────

function LevelRow({ level, side }) {
  const bg        = rowBg(level.zscore ?? level.z ?? 0)
  const z         = level.zscore ?? level.z ?? 0
  const sideColor = side === 'bid' ? GREEN : RED
  const persist   = formatPersistence(level.persistence_seconds)

  return (
    <tr style={{ background: bg }}>
      <td style={{ color: TEXT_DIM, fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', whiteSpace: 'nowrap' }}>
        {formatPrice(level.price)}
      </td>
      <td style={{ color: sideColor, fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', textAlign: 'right', whiteSpace: 'nowrap' }}>
        {formatQty(level.qty)}
      </td>
      <td style={{ color: TEXT, fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', textAlign: 'right', fontWeight: 600, whiteSpace: 'nowrap' }}>
        {formatZScore(z)}
      </td>
      <td style={{ color: TEXT_DIM, fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', textAlign: 'right', whiteSpace: 'nowrap' }}>
        {persist}
      </td>
    </tr>
  )
}

// ── Fila pivote (precio actual) ────────────────────────────────────────────

function PivotRow({ price }) {
  return (
    <tr style={{ background: 'rgba(245,158,11,0.12)', borderTop: `1px solid ${PIVOT_COLOR}`, borderBottom: `1px solid ${PIVOT_COLOR}` }}>
      <td colSpan={4} style={{ color: PIVOT_COLOR, fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', textAlign: 'center', fontWeight: 700 }}>
        {formatPrice(price)} ← actual
      </td>
    </tr>
  )
}

// ── Header de tabla ────────────────────────────────────────────────────────
// Render dos filas de header. Soporta wrap en <thead> (para la primera sección,
// arriba de la tabla) o como filas sueltas dentro de un <tbody> (para la segunda
// sección, BIDS). HTML5 sólo permite UN <thead> por <table>, por eso BIDS va
// como filas-header dentro de su tbody — válido y semánticamente equivalente.

function HeaderRows({ side }) {
  const color = side === 'bid' ? GREEN : RED
  const label = side === 'bid' ? 'BIDS' : 'ASKS'
  return (
    <>
      <tr style={{ borderBottom: `1px solid ${BORDER}` }}>
        <th colSpan={4} style={{ color, fontSize: '9px', fontWeight: 700, padding: '2px 4px', textAlign: 'left', background: BG_HEADER, letterSpacing: '0.08em' }}>
          {label}
        </th>
      </tr>
      <tr style={{ background: BG_HEADER }}>
        <th style={thStyle}>Precio</th>
        <th style={{ ...thStyle, textAlign: 'right' }}>Qty</th>
        <th style={{ ...thStyle, textAlign: 'right' }}>z</th>
        <th style={{ ...thStyle, textAlign: 'right' }}>Persist.</th>
      </tr>
    </>
  )
}

function TableHeader({ side }) {
  return (
    <thead>
      <HeaderRows side={side} />
    </thead>
  )
}

const thStyle = {
  color: TEXT_DIM,
  fontSize: '9px',
  fontWeight: 500,
  padding: '2px 4px',
  letterSpacing: '0.05em',
  textTransform: 'uppercase',
  whiteSpace: 'nowrap',
}

// ── Componente principal ───────────────────────────────────────────────────

export default function PassiveLevelsTable() {
  // Selectores específicos — no suscribirse al store completo
  const bids         = usePassiveLevelsStore((s) => s.bids)
  const asks         = usePassiveLevelsStore((s) => s.asks)
  const currentPrice = usePassiveLevelsStore((s) => s.currentPrice)
  const preset       = usePassiveLevelsStore((s) => s.preset)
  const stale        = usePassiveLevelsStore((s) => s.stale)
  const setPreset    = usePassiveLevelsStore((s) => s.setPreset)
  const applyUpdate  = usePassiveLevelsStore((s) => s.applyPassiveLevelsUpdate)

  // Ref para tracking de in-flight fetch (evita race conditions al cambiar preset rápido)
  const fetchControllerRef = useRef(null)

  // ── Fetch snapshot del backend ─────────────────────────────────────
  const fetchSnapshot = useCallback(async (activePreset) => {
    // Cancelar fetch anterior si estaba en curso
    if (fetchControllerRef.current) {
      fetchControllerRef.current.abort()
    }
    const ctrl = new AbortController()
    fetchControllerRef.current = ctrl

    try {
      const res = await fetch(`${API_BASE}?preset=${activePreset}`, { signal: ctrl.signal })
      if (!res.ok) return
      const json = await res.json()
      // El endpoint REST devuelve el mismo shape que el WS payload (data)
      if (json) applyUpdate(json)
    } catch (err) {
      if (err.name !== 'AbortError') {
        console.warn('[PassiveLevels] fetch error:', err)
      }
    }
  }, [applyUpdate])

  // ── Al mount: cargar preset desde localStorage y hacer fetch inicial ──
  useEffect(() => {
    const stored = localStorage.getItem(LS_KEY)
    const initialPreset = stored && PRESETS.includes(stored) ? stored : 'MEDIUM'
    if (initialPreset !== preset) setPreset(initialPreset)
    fetchSnapshot(initialPreset)

    return () => {
      if (fetchControllerRef.current) fetchControllerRef.current.abort()
    }
  }, []) // solo al mount

  // ── Cambio de preset ───────────────────────────────────────────────
  const handlePresetChange = useCallback((newPreset) => {
    if (newPreset === preset) return
    setPreset(newPreset)
    localStorage.setItem(LS_KEY, newPreset)
    fetchSnapshot(newPreset)
  }, [preset, setPreset, fetchSnapshot])

  // ── Ordenamiento ───────────────────────────────────────────────────
  // ASKs: descendente por precio (más alto arriba)
  // BIDs: descendente por precio (más alto arriba, más cercano al precio actual)
  const sortedAsks = [...(asks ?? [])].sort((a, b) => b.price - a.price)
  const sortedBids = [...(bids ?? [])].sort((a, b) => b.price - a.price)

  return (
    <div
      style={{
        background: BG,
        border: `1px solid ${BORDER}`,
        borderRadius: '6px',
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden',
        opacity: stale ? 0.55 : 1,
        transition: 'opacity 0.3s ease',
      }}
    >
      {/* Header */}
      <div style={{
        padding: '4px 8px',
        borderBottom: `1px solid ${BORDER}`,
        background: BG_HEADER,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'space-between',
        flexShrink: 0,
        gap: '8px',
      }}>
        <span style={{ color: TEXT_DIM, fontSize: '10px', fontWeight: 700, letterSpacing: '0.08em', textTransform: 'uppercase', whiteSpace: 'nowrap' }}>
          PASSIVE LEVELS
        </span>

        {/* Stale indicator */}
        {stale && (
          <span style={{ color: PIVOT_COLOR, fontSize: '9px', fontWeight: 600, animation: 'none' }}>
            Reconectando…
          </span>
        )}

        {/* Selector de preset */}
        <div style={{ display: 'flex', gap: '2px', flexShrink: 0 }}>
          {PRESETS.map((p) => (
            <button
              key={p}
              onClick={() => handlePresetChange(p)}
              title={PRESET_CONFIG[p].desc}
              style={{
                background:    p === preset ? '#1e3a5f' : 'transparent',
                color:         p === preset ? '#60a5fa' : TEXT_DIM,
                border:        `1px solid ${p === preset ? '#3b82f6' : BORDER}`,
                borderRadius:  '3px',
                padding:       '1px 5px',
                fontSize:      '9px',
                fontWeight:    p === preset ? 700 : 400,
                cursor:        'pointer',
                transition:    'all 0.15s ease',
                lineHeight:    '1.5',
              }}
            >
              {PRESET_CONFIG[p].label}
            </button>
          ))}
        </div>
      </div>

      {/* Cuerpo scrollable */}
      <div style={{ flex: 1, overflowY: 'auto', overflowX: 'hidden' }}>
        <table style={{ width: '100%', borderCollapse: 'collapse', tableLayout: 'fixed' }}>
          <colgroup>
            <col style={{ width: '32%' }} />
            <col style={{ width: '30%' }} />
            <col style={{ width: '18%' }} />
            <col style={{ width: '20%' }} />
          </colgroup>

          {/* ASKs arriba */}
          <TableHeader side="ask" />
          <tbody>
            {sortedAsks.length === 0 ? (
              <tr>
                <td colSpan={4} style={{ color: TEXT_DIM, fontSize: '10px', padding: '6px 4px', textAlign: 'center', fontStyle: 'italic' }}>
                  Sin niveles ask
                </td>
              </tr>
            ) : (
              sortedAsks.map((level, i) => (
                <LevelRow key={`ask-${level.price}-${i}`} level={level} side="ask" />
              ))
            )}
          </tbody>

          {/* Fila pivote — precio actual */}
          <tbody>
            {currentPrice > 0 && (
              <PivotRow price={currentPrice} />
            )}
          </tbody>

          {/* BIDs abajo — header dentro del mismo tbody (HTML5 no permite un segundo <thead>) */}
          <tbody>
            <HeaderRows side="bid" />
            {sortedBids.length === 0 ? (
              <tr>
                <td colSpan={4} style={{ color: TEXT_DIM, fontSize: '10px', padding: '6px 4px', textAlign: 'center', fontStyle: 'italic' }}>
                  Sin niveles bid
                </td>
              </tr>
            ) : (
              sortedBids.map((level, i) => (
                <LevelRow key={`bid-${level.price}-${i}`} level={level} side="bid" />
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}
