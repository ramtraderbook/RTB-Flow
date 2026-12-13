import { useEffect, useCallback, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import usePassiveLevelsStore from '../stores/passiveLevelsStore'
import { formatNumber } from '../utils/format'

// ── Constantes visuales ────────────────────────────────────────────────────
const BORDER       = 'var(--color-border)'
const TEXT_DIM     = '#94a3b8'
const GREEN        = '#22c55e'
const RED          = '#ef4444'
const PIVOT_COLOR  = '#f59e0b'
const TREND_UP     = '#22c55e'   // ↑ verde
const TREND_FLAT   = '#94a3b8'   // = gris
const TREND_DOWN   = '#f97316'   // ↓ naranja

const PRESET_CONFIG = {
  TIGHT:  { label: 'TIGHT',  desc: '$50 / ±1% — micro-walls cerca del precio'                },
  MEDIUM: { label: 'MEDIUM', desc: '$100 / ±3% — walls intradía (zona operativa típica)'     },
  WIDE:   { label: 'WIDE',   desc: '$250 / ±10% — análisis de profundidad institucional'    },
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

/**
 * Formatea segundos de peak age de forma compacta:
 * <60s    → Xs
 * <3600s  → Xm
 * <86400s → Xh
 * >=86400 → Xd
 */
function formatPeakAge(seconds) {
  if (!seconds || seconds < 0) return '0s'
  const s = Math.floor(seconds)
  if (s < 60)    return `${s}s`
  if (s < 3600)  return `${Math.floor(s / 60)}m`
  if (s < 86400) return `${Math.floor(s / 3600)}h`
  return `${Math.floor(s / 86400)}d`
}

/**
 * Color del Peak Age según antigüedad del peak.
 * < 30m:   gris dim (fresco)
 * 30m-2h:  gris claro
 * 2h-4h:   amber (envejeciendo)
 * >= 4h:   naranja (en decay)
 */
function peakAgeColor(seconds) {
  if (!seconds || seconds < 1800) return TEXT_DIM            // < 30m
  if (seconds < 7200)  return '#cbd5e1'                      // 30m-2h
  if (seconds < 14400) return '#f59e0b'                      // 2h-4h
  return '#f97316'                                           // >= 4h
}

function formatZScore(z) {
  return formatNumber(z, 1) + 'σ'
}

/**
 * Devuelve el símbolo y color para el trend del wall.
 * +1 → ↑ verde, 0 → = gris, -1 → ↓ naranja
 */
function trendIndicator(trend) {
  if (trend === 1)  return { symbol: '↑', color: TREND_UP }
  if (trend === -1) return { symbol: '↓', color: TREND_DOWN }
  return { symbol: '=', color: TREND_FLAT }
}

/**
 * Color de fondo para la celda % según pct_remaining.
 * >= 80%: sin highlight (wall intacto)
 * 50-80%: amber suave (siendo consumido)
 * < 50%: naranja (reducido sustancialmente)
 */
function pctCellBg(pct) {
  if (pct >= 0.8) return 'transparent'
  if (pct >= 0.5) return 'rgba(245,158,11,0.18)'
  return 'rgba(249,115,22,0.22)'
}

function formatPrice(price) {
  return '$' + formatNumber(price, 0)
}

function formatQty(qty) {
  return formatNumber(qty, 2) + ' BTC'
}

// ── ColumnTooltip ──────────────────────────────────────────────────────────

function ColumnTooltip({ label, content, align = 'right' }) {
  const [visible, setVisible] = useState(false)
  const [coords, setCoords] = useState({ top: 0, left: 0 })
  const ref = useRef(null)

  const show = () => {
    if (ref.current) {
      const rect = ref.current.getBoundingClientRect()
      setCoords({
        top: rect.bottom + window.scrollY + 6,
        left: align === 'right'
          ? rect.right + window.scrollX - 310
          : rect.left + window.scrollX,
      })
    }
    setVisible(true)
  }

  return (
    <span
      ref={ref}
      style={{ position: 'relative', cursor: 'help', display: 'inline-block' }}
      onMouseEnter={show}
      onMouseLeave={() => setVisible(false)}
    >
      <span style={{ borderBottom: '1px dashed var(--color-border-strong)', paddingBottom: 1 }}>{label}</span>
      {visible && createPortal(
        <div style={{
          position: 'absolute',
          top: coords.top,
          left: coords.left,
          zIndex: 99999,
          backgroundColor: 'var(--color-panel)',
          border: '1px solid var(--color-border)',
          borderRadius: 6,
          padding: '10px 12px',
          width: 310,
          boxShadow: '0 8px 32px var(--color-panel-alt)',
          pointerEvents: 'none',
          fontFamily: 'monospace',
          fontSize: '0.7rem',
        }}>
          {content}
        </div>,
        document.body
      )}
    </span>
  )
}

// ── Contenido de Tooltips ──────────────────────────────────────────────────

const TOOLTIP_PEAK = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      📊 PEAK — Tamaño máximo del wall
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Mayor qty observada desde que el wall fue trackeado
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['>= 100 BTC', '#22d3ee', 'Wall institucional grande'],
          ['50–99 BTC',  '#f59e0b', 'Wall significativo'],
          ['20–49 BTC',  '#94a3b8', 'Wall menor'],
          ['< 20 BTC',   '#475569', 'Volumen normal'],
        ].map(([range, color, desc]) => (
          <tr key={range} style={{ borderBottom: '1px solid var(--color-border)' }}>
            <td style={{ color, fontWeight: 700, paddingRight: 8, paddingTop: 3, paddingBottom: 3, whiteSpace: 'nowrap' }}>{range}</td>
            <td style={{ color: 'var(--color-text-secondary)' }}>{desc}</td>
          </tr>
        ))}
      </tbody>
    </table>
    <div style={{ marginTop: 8, padding: '5px 7px', backgroundColor: 'var(--color-panel-alt)', borderRadius: 4, borderLeft: '2px solid var(--color-border-strong)', color: 'var(--color-text-secondary)', fontStyle: 'italic', fontSize: '0.65rem' }}>
      Si el peak no se toca en más de 4h (PEAK_DECAY_AFTER_S), decae automáticamente a max(qty actual × 1.5, qty) para reflejar el estado reciente del nivel.
    </div>
  </div>
)

const TOOLTIP_PEAK_AGE = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      ⏰ PEAK AGE — Hace cuánto se midió el peak
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Tiempo desde la última actualización del peak histórico
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['< 30m',    '#22d3ee', 'Peak fresco, wall acaba de tener volumen máximo'],
          ['30m–2h',   '#94a3b8', 'Peak reciente, referencia confiable'],
          ['2h–4h',    '#f59e0b', 'Peak envejecido, evaluá si sigue siendo relevante'],
          ['>= 4h',    '#ef4444', 'Peak en decay automático'],
        ].map(([range, color, desc]) => (
          <tr key={range} style={{ borderBottom: '1px solid var(--color-border)' }}>
            <td style={{ color, fontWeight: 700, paddingRight: 8, paddingTop: 3, paddingBottom: 3, whiteSpace: 'nowrap' }}>{range}</td>
            <td style={{ color: 'var(--color-text-secondary)' }}>{desc}</td>
          </tr>
        ))}
      </tbody>
    </table>
    <div style={{ marginTop: 8, padding: '5px 7px', backgroundColor: 'var(--color-panel-alt)', borderRadius: 4, borderLeft: '2px solid var(--color-border-strong)', color: 'var(--color-text-secondary)', fontStyle: 'italic', fontSize: '0.65rem' }}>
      Tras 4h sin actualizarse, el peak baja gradualmente al max(qty × 1.5, qty actual) para no distorsionar el % restante.
    </div>
  </div>
)

const TOOLTIP_PCT = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      📉 % RESTANTE — Cuánto del peak sigue activo
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      qty actual / peak_qty
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['>= 80%', '#94a3b8', 'Wall intacto, sigue cerca del peak'],
          ['50–80%', '#f59e0b', 'Wall siendo consumido o reducido'],
          ['20–50%', '#22d3ee', 'Wall reducido sustancialmente'],
          ['< 20%',  '#ef4444', 'Wall casi consumido, próximo a salir del tracking'],
        ].map(([range, color, desc]) => (
          <tr key={range} style={{ borderBottom: '1px solid var(--color-border)' }}>
            <td style={{ color, fontWeight: 700, paddingRight: 8, paddingTop: 3, paddingBottom: 3, whiteSpace: 'nowrap' }}>{range}</td>
            <td style={{ color: 'var(--color-text-secondary)' }}>{desc}</td>
          </tr>
        ))}
      </tbody>
    </table>
    <div style={{ marginTop: 8, padding: '5px 7px', backgroundColor: 'var(--color-panel-alt)', borderRadius: 4, borderLeft: '2px solid var(--color-border-strong)', color: 'var(--color-text-secondary)', fontStyle: 'italic', fontSize: '0.65rem' }}>
      Si % se mantiene &lt; 20% por más de 3 min (TRACKED_MAX_REDUCED_S=180s), el wall se elimina del tracking.
    </div>
  </div>
)

const TOOLTIP_Z = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      📈 Z-SCORE &amp; TREND
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Significancia por banda de distancia + trend del qty (5% threshold)
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['z >= 4σ', '#ef4444', 'Wall extremadamente anómalo en su banda'],
          ['z 3–4σ',  '#f97316', 'Wall muy importante en su banda'],
          ['z 2–3σ',  '#f59e0b', 'Wall importante (umbral mínimo Z_THRESHOLD=2.0)'],
          ['↑ creciendo', '#22c55e', 'qty creciendo (>+5% vs anterior)'],
          ['= estable',   '#94a3b8', 'qty estable (±5%)'],
          ['↓ cayendo',   '#f97316', 'qty cayendo (>-5% vs anterior)'],
        ].map(([range, color, desc]) => (
          <tr key={range} style={{ borderBottom: '1px solid var(--color-border)' }}>
            <td style={{ color, fontWeight: 700, paddingRight: 8, paddingTop: 3, paddingBottom: 3, whiteSpace: 'nowrap' }}>{range}</td>
            <td style={{ color: 'var(--color-text-secondary)' }}>{desc}</td>
          </tr>
        ))}
      </tbody>
    </table>
    <div style={{ marginTop: 8, padding: '5px 7px', backgroundColor: 'var(--color-panel-alt)', borderRadius: 4, borderLeft: '2px solid var(--color-border-strong)', color: 'var(--color-text-secondary)', fontStyle: 'italic', fontSize: '0.65rem' }}>
      Z-score MAD calculado <b>por banda de distancia al precio</b> (v5) — los walls compiten solo con sus pares de banda, no con la masa de market making cercana. TIGHT 1 banda, MEDIUM 2 [0,1%][1%,3%], WIDE 3 [0,1%][1%,3%][3%,10%]. Banda esparsa (&lt;2 buckets) → fallback a stats globales del lado.
    </div>
  </div>
)

const TOOLTIP_PERSIST = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      ⏱️ PERSISTENCIA — Edad del wall
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Tiempo desde first_seen del bucket en el orderbook
    </div>
    <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: '0.65rem' }}>
      <tbody>
        {[
          ['< 30s',    '#475569', 'No elegible aún (filtro anti-spoofing)'],
          ['30s–30m',  '#22d3ee', 'Wall con relevancia inicial'],
          ['30m–4h',   '#f59e0b', 'Wall intradía consolidado'],
          ['>= 4h',    '#94a3b8', 'Wall persistente / institucional'],
        ].map(([range, color, desc]) => (
          <tr key={range} style={{ borderBottom: '1px solid var(--color-border)' }}>
            <td style={{ color, fontWeight: 700, paddingRight: 8, paddingTop: 3, paddingBottom: 3, whiteSpace: 'nowrap' }}>{range}</td>
            <td style={{ color: 'var(--color-text-secondary)' }}>{desc}</td>
          </tr>
        ))}
      </tbody>
    </table>
    <div style={{ marginTop: 8, padding: '5px 7px', backgroundColor: 'var(--color-panel-alt)', borderRadius: 4, borderLeft: '2px solid var(--color-border-strong)', color: 'var(--color-text-secondary)', fontStyle: 'italic', fontSize: '0.65rem' }}>
      Walls que reaparecen en &lt; 3s (WALL_REAPPEAR_WINDOW) conservan su first_seen original. Solo entran walls con persistencia ≥ 30s y z ≥ 2σ.
    </div>
  </div>
)

// ── Fila de nivel ──────────────────────────────────────────────────────────

function LevelRow({ level, side }) {
  const bg        = rowBg(level.zscore ?? level.z ?? 0)
  const z         = level.zscore ?? level.z ?? 0
  const sideColor = side === 'bid' ? GREEN : RED
  const persist   = formatPersistence(level.persistence_seconds)

  // Campos v2 — Tracked Walls
  const pct       = level.pct_remaining ?? 1.0
  const peakQty   = level.peak_qty ?? level.max_qty ?? level.qty ?? 0
  const trend     = trendIndicator(level.trend ?? 0)
  const pctBg     = pctCellBg(pct)
  const pctText   = Math.round(pct * 100) + '%'

  // Campos v4 — Peak Decay
  const peakAgeSec = level.peak_age_seconds ?? 0
  const peakAgeStr = formatPeakAge(peakAgeSec)
  const peakAgeCol = peakAgeColor(peakAgeSec)

  return (
    <tr style={{ background: bg }}>
      <td style={{ color: 'var(--color-neutral)', fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', whiteSpace: 'nowrap' }}>
        {formatPrice(level.price)}
      </td>
      <td style={{ color: sideColor, fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', textAlign: 'right', whiteSpace: 'nowrap' }}>
        {formatQty(level.qty)}
      </td>
      <td style={{ color: 'var(--color-neutral)', fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', textAlign: 'right', whiteSpace: 'nowrap' }}>
        {formatQty(peakQty)}
      </td>
      <td style={{ color: peakAgeCol, fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', textAlign: 'right', whiteSpace: 'nowrap' }}>
        {peakAgeStr}
      </td>
      <td className="text-fg" style={{ background: pctBg, fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', textAlign: 'right', whiteSpace: 'nowrap' }}>
        {pctText}
      </td>
      <td className="text-fg" style={{ fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', textAlign: 'right', fontWeight: 600, whiteSpace: 'nowrap' }}>
        {formatZScore(z)}{' '}
        <span style={{ color: trend.color, fontWeight: 700 }}>{trend.symbol}</span>
      </td>
      <td style={{ color: 'var(--color-neutral)', fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', textAlign: 'right', whiteSpace: 'nowrap' }}>
        {persist}
      </td>
    </tr>
  )
}

// ── Fila pivote (precio actual) ────────────────────────────────────────────

function PivotRow({ price }) {
  return (
    <tr style={{ background: 'rgba(245,158,11,0.12)', borderTop: `1px solid ${PIVOT_COLOR}`, borderBottom: `1px solid ${PIVOT_COLOR}` }}>
      <td colSpan={7} style={{ color: PIVOT_COLOR, fontFamily: 'monospace', fontSize: '10px', padding: '2px 4px', textAlign: 'center', fontWeight: 700 }}>
        {formatPrice(price)} ← actual
      </td>
    </tr>
  )
}

// ── Header de tabla ────────────────────────────────────────────────────────
// Columnas v4: Precio | Qty | Peak | Peak Age | % | z↕ | Persist.

function HeaderRows({ side }) {
  const color = side === 'bid' ? GREEN : RED
  const label = side === 'bid' ? 'BIDS' : 'ASKS'
  return (
    <>
      <tr className="border-b border-border">
        <th colSpan={7} className="bg-panel-alt" style={{ color, fontSize: '9px', fontWeight: 700, padding: '2px 4px', textAlign: 'left', letterSpacing: '0.08em' }}>
          {label}
        </th>
      </tr>
      <tr className="bg-panel-alt">
        <th className="text-fg-dim" style={thStyle}>Precio</th>
        <th className="text-fg-dim" style={{ ...thStyle, textAlign: 'right' }}>Qty</th>
        <th className="text-fg-dim" style={{ ...thStyle, textAlign: 'right' }}>
          <ColumnTooltip label="Peak" content={TOOLTIP_PEAK} align="right" />
        </th>
        <th className="text-fg-dim" style={{ ...thStyle, textAlign: 'right' }}>
          <ColumnTooltip label="Peak Age" content={TOOLTIP_PEAK_AGE} align="right" />
        </th>
        <th className="text-fg-dim" style={{ ...thStyle, textAlign: 'right' }}>
          <ColumnTooltip label="%" content={TOOLTIP_PCT} align="right" />
        </th>
        <th className="text-fg-dim" style={{ ...thStyle, textAlign: 'right' }}>
          <ColumnTooltip label="z↕" content={TOOLTIP_Z} align="right" />
        </th>
        <th className="text-fg-dim" style={{ ...thStyle, textAlign: 'right' }}>
          <ColumnTooltip label="Persist." content={TOOLTIP_PERSIST} align="right" />
        </th>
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
    if (initialPreset !== usePassiveLevelsStore.getState().preset) setPreset(initialPreset)
    fetchSnapshot(initialPreset)

    return () => {
      if (fetchControllerRef.current) fetchControllerRef.current.abort()
    }
  }, [fetchSnapshot, setPreset])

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
  const sortedAsks = [...((asks ?? []) as any[])].sort((a, b) => b.price - a.price)
  const sortedBids = [...((bids ?? []) as any[])].sort((a, b) => b.price - a.price)

  return (
    <div
      className="bg-panel"
      style={{
        height: '100%',
        display: 'flex',
        flexDirection: 'column',
        overflow: 'hidden',
        opacity: stale ? 0.55 : 1,
        transition: 'opacity 0.3s ease',
      }}
    >
      {/* Header — selector de preset (sin título, el tab ya lo provee) */}
      <div className="border-b border-border bg-panel-alt" style={{
        padding: '4px 8px',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'flex-end',
        flexShrink: 0,
        gap: '8px',
      }}>
        {/* Stale indicator */}
        {stale && (
          <span style={{ color: PIVOT_COLOR, fontSize: '9px', fontWeight: 600, animation: 'none', marginRight: 'auto' }}>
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
                background:    p === preset ? 'var(--color-primary-wash)' : 'transparent',
                color:         p === preset ? 'var(--color-focus-ring)' : 'var(--color-text-secondary)',
                border:        `1px solid ${p === preset ? 'var(--color-primary)' : BORDER}`,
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
            <col style={{ width: '23%' }} />
            <col style={{ width: '19%' }} />
            <col style={{ width: '17%' }} />
            <col style={{ width: '9%' }} />
            <col style={{ width: '8%' }} />
            <col style={{ width: '11%' }} />
            <col style={{ width: '13%' }} />
          </colgroup>

          {/* ASKs arriba */}
          <TableHeader side="ask" />
          <tbody>
            {sortedAsks.length === 0 ? (
              <tr>
                <td colSpan={7} className="text-fg-dim" style={{ fontSize: '10px', padding: '6px 4px', textAlign: 'center', fontStyle: 'italic' }}>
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
                <td colSpan={7} className="text-fg-dim" style={{ fontSize: '10px', padding: '6px 4px', textAlign: 'center', fontStyle: 'italic' }}>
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
