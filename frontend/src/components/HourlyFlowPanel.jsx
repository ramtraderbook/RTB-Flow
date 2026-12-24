import { useEffect, useState } from 'react'
import { tfColor } from '../utils/colors'
import { formatNumber, formatPercent2, formatSigned } from '../utils/format'

const HOURLY_FLOW_BASE = (import.meta.env.VITE_HOURLY_FLOW_URL || 'http://127.0.0.1:8003').replace(/\/+$/, '')
const HOURS_URL = `${HOURLY_FLOW_BASE}/api/hourly-flow?hours=72`
const HEALTH_URL = `${HOURLY_FLOW_BASE}/api/hourly-flow/health`
const MODEL_SCORE_URL = `${HOURLY_FLOW_BASE}/api/hourly-flow/model-score`
const POLL_MS = 10_000

const GREEN = '#22c55e'
const RED = '#ef4444'
const NEUTRAL = 'var(--color-neutral)'
const MUTED = 'var(--color-text-muted)'
const TEXT_DIM = 'var(--color-text-secondary)'
const AMBER = '#f59e0b'
const BID_COLOR = '#3b82f6'
const ASK_COLOR = '#f43f5e'
const SCORE_LABEL_COLORS = {
  'compra fuerte': '#22c55e',
  'venta fuerte': '#ef4444',
  neutral: '#94a3b8',
}
const CONTRIBUTION_NAMES = {
  order_flow: 'flujo',
  order_book: 'DOM',
  positioning: 'posicionamiento',
  price_volatility: 'precio',
  levels: 'niveles',
}
const SCORE_REASON_LABELS = {
  last_hour_lacks_trades: 'la última hora no tiene trades',
  last_hour_lacks_klines: 'la última hora no tiene precios',
  more_than_10pct_of_168h_lack_trades_or_depth: 'más del 10 % de las últimas 168 h sin trades o DOM',
}

const DEPTH_STATUS_META = {
  partial: { label: 'parcial', reason: 'DOM partial: muestras inválidas o bandas incompletas' },
  reseeding: { label: 're-siembra', reason: 'DOM reseeding: el libro no alcanza todas las bandas' },
  stale: { label: 'desactualizado', reason: 'DOM stale: lectura vieja o libro congelado' },
  missing: { label: 'sin datos', reason: 'DOM missing: sin datos de profundidad para esta hora' },
}

function isNum(value) {
  return typeof value === 'number' && Number.isFinite(value)
}

function compactBtc(value) {
  if (!isNum(value)) return '—'
  const abs = Math.abs(value)
  const decimals = abs >= 10 ? 0 : abs >= 1 ? 1 : 2
  return `${formatSigned(value, decimals)} BTC`
}

function fmtHourUtc(ts) {
  if (!isNum(ts)) return '—'
  const d = new Date(ts)
  const dd = String(d.getUTCDate()).padStart(2, '0')
  const mm = String(d.getUTCMonth() + 1).padStart(2, '0')
  const hh = String(d.getUTCHours()).padStart(2, '0')
  return `${dd}/${mm} ${hh}:00`
}

function depthMeta(status) {
  const key = status || 'missing'
  if (DEPTH_STATUS_META[key]) return DEPTH_STATUS_META[key]
  return { label: String(key), reason: `DOM ${key}: estado de profundidad no válido` }
}

function signColor(value) {
  if (!isNum(value)) return MUTED
  if (value > 0) return GREEN
  if (value < 0) return RED
  return NEUTRAL
}

function firstUsableImbalance(row) {
  const status = row.depth_status || 'missing'
  if (status !== 'ok' && status !== 'partial') return null
  const depth = row.depth && typeof row.depth === 'object' ? row.depth : {}
  for (const bandKey of ['2', '5']) {
    const band = depth[bandKey]
    if (band && isNum(band.imbalance)) return band.imbalance
  }
  return null
}

function computeReading(row) {
  if (!isNum(row.large_net)) return '—'
  const large = row.large_net
  const largeText = large > 0 ? 'Grandes compran' : large < 0 ? 'Grandes venden' : 'Grandes neutro'
  const imb = firstUsableImbalance(row)
  if (!isNum(imb)) return `${largeText} · DOM sin datos`
  if (imb === 0) return `${largeText} · DOM neutro`
  const agree = (large > 0 && imb > 0) || (large < 0 && imb < 0)
  const oppose = (large > 0 && imb < 0) || (large < 0 && imb > 0)
  if (agree) return `${largeText} · DOM apoya`
  if (oppose) return `${largeText} · DOM en contra`
  return `${largeText} · DOM neutro`
}

function scoreLabelColor(label) {
  const key = typeof label === 'string' ? label.trim().toLowerCase() : ''
  return SCORE_LABEL_COLORS[key] || SCORE_LABEL_COLORS.neutral
}

function fmtUtcHhMm(iso) {
  if (typeof iso !== 'string' || !iso.trim()) return null
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return null
  const hh = String(d.getUTCHours()).padStart(2, '0')
  const mm = String(d.getUTCMinutes()).padStart(2, '0')
  return `${hh}:${mm}`
}

function formatExposure(exposure) {
  if (!isNum(exposure)) return null
  const pct = exposure * 100
  if (Math.abs(pct) < 0.5) return 'Sin posición'
  const side = pct > 0 ? 'Largo' : 'Corto'
  return `${side} ${formatNumber(Math.round(Math.abs(pct)), 0)} %`
}

function topContributions(contributions) {
  if (!contributions || typeof contributions !== 'object') return '—'
  const items = Object.entries(contributions)
    .filter(([, value]) => isNum(value) && value !== 0)
    .sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))
    .slice(0, 2)
  if (items.length === 0) return '—'
  return items
    .map(([key, value]) => {
      const name = CONTRIBUTION_NAMES[key] || key
      const arrow = value > 0 ? '▲' : '▼'
      return `${arrow} ${name}`
    })
    .join(' · ')
}

function scoreReason(score, status) {
  if (status === 'not_available') {
    const raw = score && score.data_quality ? score.data_quality.not_available_reasons : null
    const reasons = Array.isArray(raw)
      ? raw
          .filter((r) => typeof r === 'string' && r)
          .map((r) => SCORE_REASON_LABELS[r] || r)
      : []
    return reasons.length > 0 ? reasons.join(' · ') : 'datos insuficientes'
  }
  if (status === 'stale') return 'lectura desactualizada (más de 2 h 30 min)'
  if (status === 'missing') return 'sin archivo de puntaje'
  if (status === 'error') return 'no se pudo leer el puntaje'
  return 'datos insuficientes'
}

function netCellProps(value) {
  if (!isNum(value)) return { text: '—', title: 'Sin dato', color: MUTED }
  return {
    text: compactBtc(value),
    title: `${formatSigned(value, 4)} BTC`,
    color: signColor(value),
  }
}

function DepthBand({ bandKey, band, greyed, reason }) {
  if (!band || !isNum(band.imbalance)) {
    const title = reason || `DOM ${bandKey}%: banda sin datos suficientes`
    return (
      <div title={title} style={{ display: 'flex', alignItems: 'center', gap: 4, color: MUTED }}>
        <span style={{ width: 20, fontSize: 10 }}>{bandKey}%</span>
        <span>—</span>
      </div>
    )
  }
  const imb = band.imbalance
  const color = imb > 0 ? BID_COLOR : imb < 0 ? ASK_COLOR : NEUTRAL
  const width = Math.max(0, Math.min(50, Math.abs(imb) * 50))
  const title = `DOM ${bandKey}% — Bid ${formatNumber(band.bid, 2)} BTC · Ask ${formatNumber(band.ask, 2)} BTC · Imbalance ${formatPercent2(imb * 100)}`
  return (
    <div
      title={title}
      style={{
        display: 'flex',
        alignItems: 'center',
        gap: 3,
        opacity: greyed ? 0.72 : 1,
        color: greyed ? MUTED : TEXT_DIM,
      }}
    >
      <span style={{ width: 20, fontSize: 10, color: MUTED }}>{bandKey}%</span>
      <span style={{ width: 8, textAlign: 'center', color }}>{imb > 0 ? '▲' : imb < 0 ? '▼' : '→'}</span>
      <span
        style={{
          position: 'relative',
          width: 28,
          height: 4,
          backgroundColor: 'var(--color-border)',
          display: 'inline-block',
          flexShrink: 0,
        }}
      >
        <span
          style={{
            position: 'absolute',
            top: 0,
            bottom: 0,
            left: imb >= 0 ? '50%' : `${50 - width}%`,
            width: `${width}%`,
            backgroundColor: color,
            display: 'block',
          }}
        />
      </span>
      <span style={{ minWidth: 46, textAlign: 'right', color: greyed ? MUTED : color }}>
        {formatPercent2(imb * 100)}
      </span>
    </div>
  )
}

function DepthCell({ row }) {
  const status = row.depth_status || 'missing'
  const meta = depthMeta(status)

  if (status !== 'ok' && status !== 'partial') {
    return (
      <td
        data-testid="cell-dom"
        title={meta.reason}
        style={{ padding: '4px 8px', color: MUTED, whiteSpace: 'nowrap' }}
      >
        <span style={{ fontSize: 10 }}>{meta.label}</span> <span>· —</span>
      </td>
    )
  }

  const depth = row.depth && typeof row.depth === 'object' ? row.depth : {}
  const partial = status === 'partial'
  return (
    <td
      data-testid="cell-dom"
      title={partial ? meta.reason : undefined}
      style={{
        padding: '4px 8px',
        color: partial ? MUTED : TEXT_DIM,
        opacity: partial ? 0.85 : 1,
      }}
    >
      {partial && (
        <div style={{ color: AMBER, fontSize: 9, lineHeight: 1.1 }} title={meta.reason}>
          {meta.label}
        </div>
      )}
      <DepthBand bandKey="2" band={depth['2']} greyed={partial} reason={partial ? meta.reason : undefined} />
      <DepthBand bandKey="5" band={depth['5']} greyed={partial} reason={partial ? meta.reason : undefined} />
    </td>
  )
}

async function fetchJson(url) {
  const response = await fetch(url)
  let body = null
  try {
    body = await response.json()
  } catch {
    body = null
  }
  if (!response.ok) {
    const raw = body && typeof body === 'object' ? (body.detail ?? body.error ?? body.message) : null
    const detail = typeof raw === 'string' ? raw : raw ? JSON.stringify(raw) : `HTTP ${response.status}`
    const err = new Error(detail)
    err.status = response.status
    throw err
  }
  return body
}

function extractRows(payload) {
  const list = Array.isArray(payload) ? payload : payload && Array.isArray(payload.hours) ? payload.hours : null
  if (!list) return null
  return list
    .filter((row) => row && typeof row === 'object')
    .slice()
    .sort((a, b) => (Number(b.ts) || 0) - (Number(a.ts) || 0))
}

function ModelScoreStrip({ score }) {
  const status = score && typeof score === 'object' ? score.status : 'error'
  const info = (
    <span
      data-testid="model-score-info"
      style={{ marginLeft: 'auto', color: MUTED, fontSize: 9, whiteSpace: 'nowrap', flexShrink: 0 }}
    >
      Informativo · no opera
    </span>
  )

  if (!score || status !== 'ok') {
    return (
      <div
        data-testid="model-score-strip"
        className="px-3 py-2 border-b border-border flex-shrink-0"
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          gap: '4px 10px',
          minWidth: 0,
          maxWidth: '100%',
          boxSizing: 'border-box',
          color: MUTED,
          fontSize: 10,
          lineHeight: 1.35,
        }}
      >
        <span style={{ color: MUTED }}>Modelo</span>
        <span data-testid="model-score-unavailable" style={{ color: MUTED, fontWeight: 600 }}>
          Sin puntaje
        </span>
        <span data-testid="model-score-reason" style={{ color: MUTED, minWidth: 0, overflowWrap: 'anywhere' }}>
          {scoreReason(score, status)}
        </span>
        {info}
      </div>
    )
  }

  const scorePct = isNum(score.score_percentile)
    ? Math.max(0, Math.min(100, score.score_percentile))
    : null
  const color = scoreLabelColor(score.label)
  const exposureText = formatExposure(score.target_exposure)
  const nextDecision = fmtUtcHhMm(score.next_decision_ts)
  const pushes = topContributions(score.contributions_ridge)
  const labelText = typeof score.label === 'string' && score.label ? score.label : 'sin etiqueta'

  return (
    <div
      data-testid="model-score-strip"
      className="px-3 py-2 border-b border-border flex-shrink-0"
      style={{
        display: 'flex',
        flexWrap: 'wrap',
        alignItems: 'center',
        gap: '6px 12px',
        minWidth: 0,
        maxWidth: '100%',
        boxSizing: 'border-box',
        color: TEXT_DIM,
        fontSize: 10,
        lineHeight: 1.35,
      }}
    >
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, flex: '1 1 220px', minWidth: 0, maxWidth: '100%' }}>
        <span style={{ color: TEXT_DIM, whiteSpace: 'nowrap' }}>Modelo</span>
        <span
          data-testid="model-score-gauge"
          title={`Puntaje ${scorePct === null ? '—' : formatNumber(scorePct, 2)} de 100`}
          style={{
            position: 'relative',
            flex: '1 1 120px',
            minWidth: 100,
            maxWidth: 260,
            height: 6,
            backgroundColor: 'var(--color-border)',
            borderRadius: 3,
          }}
        >
          <span
            data-testid="model-score-fill"
            style={{
              position: 'absolute',
              left: 0,
              top: 0,
              bottom: 0,
              width: `${scorePct ?? 0}%`,
              backgroundColor: color,
              borderRadius: 3,
              display: 'block',
            }}
          />
          {[10, 50, 90].map((mark) => (
            <span
              key={mark}
              data-testid={`model-score-mark-${mark}`}
              title={`${mark}`}
              style={{
                position: 'absolute',
                left: `${mark}%`,
                top: -2,
                bottom: -2,
                width: 1,
                backgroundColor: TEXT_DIM,
                opacity: 0.75,
                display: 'block',
              }}
            />
          ))}
        </span>
        <span
          data-testid="model-score-value"
          className="font-mono"
          style={{ color, fontWeight: 700, fontSize: 11, minWidth: 34, textAlign: 'right', whiteSpace: 'nowrap' }}
        >
          {scorePct === null ? '—' : formatNumber(scorePct, 1)}
        </span>
        <span data-testid="model-score-label" style={{ color, fontSize: 10, fontWeight: 600, whiteSpace: 'nowrap' }}>
          {labelText}
        </span>
      </span>

      <span data-testid="model-score-position" style={{ color: TEXT_DIM, whiteSpace: 'nowrap' }}>
        <span style={{ color: MUTED }}>Postura: </span>
        {exposureText || '—'}
      </span>

      {nextDecision && (
        <span data-testid="model-score-next-decision" style={{ color: MUTED, whiteSpace: 'nowrap' }}>
          próxima decisión {nextDecision} UTC
        </span>
      )}

      <span data-testid="model-score-pushes" style={{ color: TEXT_DIM, whiteSpace: 'nowrap' }}>
        <span style={{ color: MUTED }}>Qué empuja: </span>
        {pushes}
      </span>

      {info}
    </div>
  )
}

export default function HourlyFlowPanel() {
  const [state, setState] = useState({ rows: [], stale: false, error: null, loaded: false, modelScore: null })

  useEffect(() => {
    let cancelled = false
    let inFlight = false

    const refresh = async () => {
      if (inFlight) return
      inFlight = true
      const [hoursRes, healthRes, scoreRes] = await Promise.allSettled([
        fetchJson(HOURS_URL),
        fetchJson(HEALTH_URL),
        fetchJson(MODEL_SCORE_URL),
      ])
      inFlight = false
      if (cancelled) return

      let nextRows = null
      let stale = false
      let error = null

      if (hoursRes.status === 'fulfilled') {
        const parsed = extractRows(hoursRes.value)
        if (parsed) {
          nextRows = parsed
        } else {
          stale = true
          error = 'Respuesta inválida del servicio'
        }
      } else {
        stale = true
        error = hoursRes.reason?.message || 'Error de red'
      }

      if (healthRes.status === 'fulfilled') {
        const health = healthRes.value
        if (!health || health.status !== 'ok') {
          stale = true
          error = error || (health && health.error) || `Servicio ${health && health.status ? health.status : 'no disponible'}`
        }
      } else {
        stale = true
        error = error || healthRes.reason?.message || 'Health check falló'
      }

      let nextModelScore = null
      if (scoreRes.status === 'fulfilled') {
        const body = scoreRes.value
        nextModelScore = body && typeof body === 'object' ? body : { status: 'error' }
      } else if (scoreRes.reason?.status === 404) {
        // Older service without the endpoint: hide the strip.
        nextModelScore = null
      } else {
        nextModelScore = { status: 'error' }
      }

      // One state commit per poll: one render even when the payload is unchanged.
      setState((prev) => ({
        rows: nextRows !== null ? nextRows : prev.rows,
        stale,
        error,
        loaded: true,
        modelScore: nextModelScore,
      }))
    }

    refresh()
    const timer = setInterval(refresh, POLL_MS)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [])

  const { rows, stale, error, loaded, modelScore } = state

  return (
    <div className="rounded flex flex-col w-full bg-panel-alt border border-border overflow-hidden">
      <div className="px-3 py-2 flex items-center gap-2 border-b border-border flex-shrink-0">
        <div className="w-1 h-4 rounded" style={{ backgroundColor: tfColor('1h') }} />
        <span className="text-xs font-semibold tracking-widest" style={{ color: TEXT_DIM }}>
          FLUJO POR HORA
        </span>
        <span
          style={{
            color: tfColor('1h'),
            backgroundColor: '#1e3a5f',
            borderRadius: 3,
            padding: '1px 5px',
            fontSize: 9,
            fontWeight: 700,
          }}
        >
          1h
        </span>
        {stale && (
          <span
            role="status"
            data-testid="hourly-flow-disconnected"
            title={`Servicio no disponible: ${error || 'sin conexión'}`}
            style={{
              marginLeft: 'auto',
              display: 'inline-flex',
              alignItems: 'center',
              gap: 4,
              color: RED,
              backgroundColor: 'rgba(239,68,68,0.12)',
              border: '1px solid rgba(239,68,68,0.45)',
              borderRadius: 3,
              padding: '1px 6px',
              fontSize: 9,
              fontWeight: 700,
            }}
          >
            <span style={{ width: 5, height: 5, borderRadius: '50%', backgroundColor: RED, display: 'inline-block' }} />
            Desconectado
          </span>
        )}
      </div>

      {modelScore !== null && <ModelScoreStrip score={modelScore} />}

      <div
        data-testid="hourly-flow-data"
        style={{
          opacity: stale ? 0.55 : 1,
          transition: 'opacity 0.3s ease',
          overflowX: 'auto',
        }}
      >
        {rows.length === 0 ? (
          <div className="px-3 py-4 text-center font-mono" style={{ color: MUTED, fontSize: 11 }}>
            {loaded ? 'Sin datos del indicador' : 'Cargando…'}
          </div>
        ) : (
          <div style={{ maxHeight: 24 * 27 + 24, overflowY: 'auto' }}>
            <table
              style={{
                width: '100%',
                minWidth: 640,
                borderCollapse: 'separate',
                borderSpacing: 0,
                fontFamily: 'monospace',
                fontSize: 11,
              }}
            >
              <thead>
                <tr style={{ color: MUTED, fontSize: 10, letterSpacing: '0.05em' }}>
                  <th style={{ position: 'sticky', top: 0, background: 'var(--color-panel)', textAlign: 'left', padding: '5px 8px', borderBottom: '1px solid var(--color-border)' }}>Hora UTC</th>
                  <th style={{ position: 'sticky', top: 0, background: 'var(--color-panel)', textAlign: 'right', padding: '5px 8px', borderBottom: '1px solid var(--color-border)' }}>Grandes</th>
                  <th style={{ position: 'sticky', top: 0, background: 'var(--color-panel)', textAlign: 'right', padding: '5px 8px', borderBottom: '1px solid var(--color-border)' }}>Chicos</th>
                  <th style={{ position: 'sticky', top: 0, background: 'var(--color-panel)', textAlign: 'right', padding: '5px 8px', borderBottom: '1px solid var(--color-border)' }}>Delta total</th>
                  <th style={{ position: 'sticky', top: 0, background: 'var(--color-panel)', textAlign: 'left', padding: '5px 8px', borderBottom: '1px solid var(--color-border)' }}>DOM</th>
                  <th style={{ position: 'sticky', top: 0, background: 'var(--color-panel)', textAlign: 'left', padding: '5px 8px', borderBottom: '1px solid var(--color-border)' }}>Lectura</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row, index) => {
                  const large = netCellProps(row.large_net)
                  const small = netCellProps(row.small_net)
                  const total = netCellProps(row.total_net)
                  const incomplete = row.trades_complete === false
                  const rowBg = !row.closed
                    ? 'rgba(59,130,246,0.07)'
                    : incomplete
                      ? 'rgba(245,158,11,0.07)'
                      : index % 2 === 1
                        ? 'var(--color-row-alt)'
                        : 'transparent'
                  return (
                    <tr
                      key={row.ts}
                      data-testid="hourly-flow-row"
                      data-ts={row.ts}
                      style={{ backgroundColor: rowBg }}
                    >
                      <td
                        data-testid="cell-hour"
                        title={isNum(row.ts) ? new Date(row.ts).toISOString() : undefined}
                        style={{
                          padding: '4px 8px',
                          color: TEXT_DIM,
                          borderBottom: '1px solid var(--color-border-row)',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        <span>{fmtHourUtc(row.ts)}</span>
                        {!row.closed && (
                          <span
                            style={{
                              marginLeft: 5,
                              color: '#93c5fd',
                              backgroundColor: 'rgba(59,130,246,0.15)',
                              border: '1px solid #3b82f6',
                              borderRadius: 3,
                              padding: '0 4px',
                              fontSize: 9,
                              fontWeight: 700,
                            }}
                          >
                            LIVE
                          </span>
                        )}
                        {incomplete && (
                          <span
                            title="Trades incompletos: hueco de agg_trade_id"
                            style={{ marginLeft: 5, color: AMBER, fontSize: 9 }}
                          >
                            ⚠ incompleto
                          </span>
                        )}
                      </td>
                      <td
                        data-testid="cell-large"
                        title={large.title}
                        style={{
                          padding: '4px 8px',
                          textAlign: 'right',
                          color: large.color,
                          fontWeight: 600,
                          borderBottom: '1px solid var(--color-border-row)',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {large.text}
                      </td>
                      <td
                        data-testid="cell-small"
                        title={small.title}
                        style={{
                          padding: '4px 8px',
                          textAlign: 'right',
                          color: small.color,
                          borderBottom: '1px solid var(--color-border-row)',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {small.text}
                      </td>
                      <td
                        data-testid="cell-total"
                        title={total.title}
                        style={{
                          padding: '4px 8px',
                          textAlign: 'right',
                          color: total.color,
                          borderBottom: '1px solid var(--color-border-row)',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {total.text}
                      </td>
                      <DepthCell row={row} />
                      <td
                        data-testid="cell-reading"
                        style={{
                          padding: '4px 8px',
                          color: TEXT_DIM,
                          borderBottom: '1px solid var(--color-border-row)',
                          whiteSpace: 'nowrap',
                        }}
                      >
                        {computeReading(row)}
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  )
}
