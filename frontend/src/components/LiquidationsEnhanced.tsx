import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { formatNumber, formatUSD } from '../utils/format'
import { tfColor } from '../utils/colors'
import InfoTooltip from './InfoTooltip'
import { pickByPrefix } from '../utils/selectors'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

const GREEN = '#22c55e'
const RED = '#ef4444'
const BLUE = '#3b82f6'
const YELLOW = '#f59e0b'
const GRAY = '#94a3b8'
const BORDER = 'var(--color-border)'
const BG_ALT = 'var(--color-row-alt)'

const TOOLTIP_LIQUIDATIONS_OF = (
  <div>
    <div style={{ color: 'var(--color-text)', fontWeight: 700, marginBottom: 6, fontSize: '0.7rem', letterSpacing: '0.05em' }}>
      LIQUIDATIONS (OF) — Liquidaciones agregadas por TF
    </div>
    <div style={{ color: 'var(--color-text-secondary)', marginBottom: 8, fontSize: '0.65rem' }}>
      Resume liquidaciones por ventana y las clasifica según dominancia, severidad y contexto.
    </div>
    <div style={{ display: 'grid', gap: 5, color: 'var(--color-text-secondary)', fontSize: '0.65rem', lineHeight: 1.35 }}>
      <div><span style={{ color: RED, fontWeight: 700 }}>LONGS</span> dominan = longs liquidados; presión vendedora.</div>
      <div><span style={{ color: GREEN, fontWeight: 700 }}>SHORTS</span> dominan = shorts liquidados; presión compradora.</div>
      <div><span style={{ color: YELLOW, fontWeight: 700 }}>HIGH/EXTREME</span> = evento fuera de lo normal.</div>
      <div><span style={{ color: GREEN, fontWeight: 700 }}>CONTINUATION</span> = liquidaciones apoyan continuación.</div>
      <div><span style={{ color: RED, fontWeight: 700 }}>EXHAUSTION</span> = posible barrida final/reversión.</div>
      <div><span style={{ color: RED, fontWeight: 700 }}>CASCADE</span> = aceleración de liquidaciones en 60s.</div>
    </div>
  </div>
)

function Badge({ label, color, bg }) {
  return (
    <span
      className="inline-flex items-center rounded px-2 py-0.5 text-[10px] font-semibold tracking-wide"
      style={{ color: color === RED ? 'var(--color-text)' : color, backgroundColor: bg || `${color}20` }}
    >
      {color === RED && <span aria-hidden="true" style={{ color: RED }}>●</span>}{label}
    </span>
  )
}

function severityStyle(severity) {
  if (severity === 'WARMING_UP') return { color: GRAY, bg: '#94a3b820' }
  if (severity === 'LOW' || severity === 'PRELIMINARY') return { color: YELLOW, bg: '#f59e0b20' }
  if (severity === 'EXTREME') return { color: RED, bg: '#ef444420' }
  if (severity === 'HIGH') return { color: YELLOW, bg: '#f59e0b20' }
  if (severity === 'NORMAL') return { color: BLUE, bg: '#3b82f620' }
  return { color: GRAY, bg: '#94a3b820' }
}

function readinessStyle(readiness) {
  if (readiness === 'mature') return { color: GREEN, bg: '#22c55e20', label: 'MATURE' }
  if (readiness === 'preliminary') return { color: YELLOW, bg: '#f59e0b20', label: 'PRELIM' }
  return { color: GRAY, bg: '#94a3b820', label: 'WARM-UP' }
}

function contextStyle(context) {
  if (context === 'CONTINUATION') return { color: GREEN, bg: '#22c55e20', label: 'CONTINUATION' }
  if (context === 'EXHAUSTION') return { color: RED, bg: '#ef444420', label: 'EXHAUSTION' }
  return { color: GRAY, bg: '#94a3b820', label: 'NEUTRAL' }
}

function dominantStyle(dominant) {
  if (dominant === 'LONGS') return { color: RED, bg: '#ef444420', label: 'LONGS' }
  if (dominant === 'SHORTS') return { color: GREEN, bg: '#22c55e20', label: 'SHORTS' }
  if (dominant === 'BALANCED') return { color: GRAY, bg: '#94a3b820', label: 'BALANCED' }
  return { color: GRAY, bg: '#94a3b820', label: 'BALANCED' }
}

function signalLabel(signal) {
  if (signal === 'SHORT_SQUEEZE') return 'SHORT_SQUEEZE'
  if (signal === 'LONG_SQUEEZE') return 'LONG_SQUEEZE'
  return 'BALANCED'
}

function dominantBadgeLabel(row) {
  return dominantStyle(row.dominant).label
}

function signalBadgeLabel(row) {
  if (row.readiness === 'mature') return signalLabel(row.signal)
  return null
}

function confidenceLabel(row) {
  if (row.readiness !== 'mature' || !row.percentileReady) return '—'
  return `${formatNumber(row.confidenceScore, 0)}%`
}

function severityText(severity) {
  if (severity === 'PRELIMINARY') return 'LOW'
  return severity || 'WARMING_UP'
}

function MiniBar({ longValue, shortValue }) {
  const total = (longValue || 0) + (shortValue || 0)
  const longPct = total > 0 ? (longValue / total) * 100 : 0
  const shortPct = total > 0 ? (shortValue / total) * 100 : 0

  return (
    <div className="h-2 rounded overflow-hidden flex" style={{ backgroundColor: BORDER }}>
      <div style={{ width: `${longPct}%`, backgroundColor: RED, transition: 'width 0.3s ease' }} />
      <div style={{ width: `${shortPct}%`, backgroundColor: GREEN, transition: 'width 0.3s ease' }} />
    </div>
  )
}

// Lee exclusivamente liq_cascade_* y liq_*_{tf} (readiness, volumes, counts,
// imbalance, dominant, signal, severity, context, percentiles, etc.).
// Prefijo 'liq_' cubre 100%.
const LIQUIDATIONS_TABLE_PREFIXES = ['liq_']

export default function LiquidationsEnhanced() {
  const of = useStore(useShallow((s) => pickByPrefix(s.indicators?.orderflow || {}, LIQUIDATIONS_TABLE_PREFIXES)))

  const cascadeActive = of['liq_cascade_active']
  const cascadeDirection = of['liq_cascade_direction']
  const cascadeCount = of['liq_cascade_count']
  const cascadeVolume = of['liq_cascade_volume']

  const rows = TIMEFRAMES.map((tf) => {
    const readiness = of[`liq_readiness_${tf}`] ?? 'warming_up'
    const longVol = of[`liq_long_volume_${tf}`] ?? 0
    const shortVol = of[`liq_short_volume_${tf}`] ?? 0
    const longCount = of[`liq_long_count_${tf}`] ?? 0
    const shortCount = of[`liq_short_count_${tf}`] ?? 0
    const totalCount = of[`liq_total_count_${tf}`] ?? 0
    const totalValue = of[`liq_total_value_usd_${tf}`] ?? 0
    const imbalance = of[`liq_imbalance_pct_${tf}`] ?? 0
    const dominant = of[`liq_dominant_${tf}`] ?? 'BALANCED'
    const signal = of[`liq_signal_${tf}`] ?? 'BALANCED'
    const severity = of[`liq_severity_${tf}`] ?? 'WARMING_UP'
    const context = of[`liq_context_${tf}`] ?? 'NEUTRAL'
    const aboveAvg = of[`liq_above_avg_${tf}`] ?? false
    const barsHistory = of[`liq_history_bars_${tf}`] ?? 0
    const windowLabel = of[`liq_window_label_${tf}`] ?? ''
    const priceDirection = of[`liq_price_direction_${tf}`] ?? 'FLAT'
    const confidenceScore = of[`liq_confidence_score_${tf}`] ?? 0
    const valuePct = of[`liq_value_percentile_${tf}`]
    const countPct = of[`liq_count_percentile_${tf}`]
    const percentileReady = of[`liq_percentile_ready_${tf}`] ?? false
    return { tf, readiness, longVol, shortVol, longCount, shortCount, totalCount, totalValue, imbalance, dominant, signal, severity, context, aboveAvg, barsHistory, windowLabel, priceDirection, confidenceScore, valuePct, countPct, percentileReady }
  })

  const latestWindow = rows.find((row) => row.totalCount > 0) || rows[0]

  return (
    <div className="rounded bg-panel-alt border border-border">
      <div className="px-4 py-2 flex items-center gap-2 flex-shrink-0 border-b border-border">
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#e11d48' }} />
        <span className="text-sm font-semibold tracking-widest text-fg-dim">LIQUIDATIONS (OF)</span>
        <span className="text-[10px] text-fg-dim">
          <InfoTooltip label="?" content={TOOLTIP_LIQUIDATIONS_OF} align="left" />
        </span>
        {cascadeActive && (
          <Badge
            label={`CASCADE ${cascadeDirection || ''}`.trim()}
            color={RED}
            bg="#ef444420"
          />
        )}
        {cascadeActive && (
          <span className="ml-auto text-xs font-mono" style={{ color: GRAY }}>
            {cascadeCount} events · {formatNumber(cascadeVolume, 2)} BTC
          </span>
        )}
      </div>

      <div className="p-3 space-y-3 font-mono text-xs">
        {cascadeActive && latestWindow && (
          <div className="rounded p-3" style={{ backgroundColor: '#ef444415', border: `1px solid ${RED}40` }}>
            <div className="flex items-center gap-2 mb-1">
              <span className="text-sm font-semibold" style={{ color: 'var(--color-text)' }}><span aria-hidden="true" style={{ color: RED }}>●</span>CASCADE</span>
              <Badge label={cascadeDirection || '—'} color={RED} bg="#ef444420" />
            </div>
            <div className="text-xs" style={{ color: GRAY }}>
              {cascadeCount} events / 60s · {formatNumber(cascadeVolume, 2)} BTC
            </div>
          </div>
        )}

        <div className="grid gap-2">
          {rows.map((row, i) => {
            const sev = severityStyle(row.severity)
            const ctx = contextStyle(row.context)
            const dom = dominantStyle(row.dominant)
            const tfTag = tfColor(row.tf)

            return (
              <div
                key={row.tf}
                className="rounded p-3"
                style={{
                  backgroundColor: i % 2 === 1 ? BG_ALT : 'transparent',
                  border: `1px solid ${BORDER}`,
                }}
              >
                <div className="flex items-center justify-between gap-2 mb-2">
                  <div className="flex items-center gap-2">
                    <span className="font-semibold text-sm" style={{ color: tfTag }}>{row.tf}</span>
                    <Badge label={row.windowLabel} color={tfTag} bg={`${tfTag}20`} />
                    <Badge {...readinessStyle(row.readiness)} />
                    {row.aboveAvg && <Badge label="ABOVE AVG" color={YELLOW} bg="#f59e0b20" />}
                  </div>
                  <div className="flex items-center gap-2 flex-wrap justify-end">
                    <Badge label={dominantBadgeLabel(row)} color={row.readiness === 'mature' ? dom.color : GRAY} bg={row.readiness === 'mature' ? dom.bg : '#94a3b820'} />
                    {signalBadgeLabel(row) && <Badge label={signalBadgeLabel(row)} color={signalBadgeColor(row)} bg={signalBadgeBg(row)} />}
                    <Badge label={ctx.label} color={ctx.color} bg={ctx.bg} />
                    <Badge label={severityText(row.severity)} color={sev.color} bg={sev.bg} />
                  </div>
                </div>

                <MiniBar longValue={row.longVol} shortValue={row.shortVol} />

                <div className="grid grid-cols-4 gap-2 mt-2 text-[11px]" style={{ color: GRAY }}>
                  <div>
                    <div>Longs</div>
                    <div className="font-semibold" style={{ color: RED }}>{formatNumber(row.longVol, 2)} BTC · {row.longCount || 0}</div>
                  </div>
                  <div>
                    <div>Shorts</div>
                    <div className="font-semibold" style={{ color: GREEN }}>{formatNumber(row.shortVol, 2)} BTC · {row.shortCount || 0}</div>
                  </div>
                  <div>
                    <div>Imbalance</div>
                    <div className="font-semibold" style={{ color: row.imbalance >= 0 ? GREEN : RED }}>{row.imbalance >= 0 ? '+' : ''}{formatNumber(row.imbalance, 2)}%</div>
                  </div>
                  <div>
                    <div>Value</div>
                    <div className="font-semibold" style={{ color: 'var(--color-text)' }}>{formatUSD(row.totalValue || 0)}</div>
                  </div>
                </div>

                <div className="mt-2 flex items-center gap-2 text-[10px]" style={{ color: GRAY }}>
                  <span>{row.totalCount || 0} events</span>
                  <span>·</span>
                  <span>{row.priceDirection}</span>
                  <span>·</span>
                  <span>{row.barsHistory} bars</span>
                  <span>·</span>
                  <span>Pv {row.percentileReady ? `${formatNumber(row.valuePct, 0)}%` : '—'}</span>
                  <span>·</span>
                  <span>Pc {row.percentileReady ? `${formatNumber(row.countPct, 0)}%` : '—'}</span>
                  <span>·</span>
                  <span>Conf {confidenceLabel(row)}</span>
                </div>
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}

function signalBadgeColor(row) {
  if (row.readiness === 'mature') {
    return row.signal === 'SHORT_SQUEEZE' ? GREEN : row.signal === 'LONG_SQUEEZE' ? RED : GRAY
  }
  return GRAY
}

function signalBadgeBg(row) {
  if (row.readiness === 'mature') {
    return row.signal === 'SHORT_SQUEEZE' ? '#22c55e20' : row.signal === 'LONG_SQUEEZE' ? '#ef444420' : '#94a3b820'
  }
  return '#94a3b820'
}
