import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { tfColor } from '../utils/colors'
import { formatNumber } from '../utils/format'
import { pickByPrefix } from '../utils/selectors'

const TFS = ['5m', '15m', '1h', '4h', '1D']

// Lee exclusivamente naked_vpoc_*_{tf} (nearest above/below[+dist/+bars], count).
// Prefijo 'naked_vpoc_' cubre 100%.
const NAKED_VPOC_TABLE_PREFIXES = ['naked_vpoc_']

function fmtPrice(val) {
  if (val == null) return '—'
  return val.toLocaleString('es-AR', { minimumFractionDigits: 0, maximumFractionDigits: 0 })
}

function fmtDist(val) {
  if (val == null) return '—'
  const sign = val >= 0 ? '+' : ''
  return `${sign}${formatNumber(val, 2)}%`
}

export default function NakedVpocsCrossTable() {
  const of = useStore(useShallow((s) => pickByPrefix(s.indicators?.orderflow || {}, NAKED_VPOC_TABLE_PREFIXES)))

  const rows = TFS.map((tf) => {
    const abovePrice = of[`naked_vpoc_nearest_above_${tf}`] ?? null
    const belowPrice = of[`naked_vpoc_nearest_below_${tf}`] ?? null
    const aboveDist  = of[`naked_vpoc_nearest_above_dist_${tf}`] ?? null
    const belowDist  = of[`naked_vpoc_nearest_below_dist_${tf}`] ?? null
    const aboveBars  = of[`naked_vpoc_nearest_above_bars_${tf}`] ?? null
    const belowBars  = of[`naked_vpoc_nearest_below_bars_${tf}`] ?? null
    const count      = of[`naked_vpoc_count_${tf}`] ?? 0
    return { tf, abovePrice, belowPrice, aboveDist, belowDist, aboveBars, belowBars, count }
  })

  const hasAny = rows.some((r) => r.count > 0)

  return (
    <div className="rounded bg-panel-alt border border-border">
      <div className="px-4 py-2 flex items-center gap-2 justify-between border-b border-border">
        <div className="flex items-center gap-2">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: '#f59e0b' }} />
          <span className="text-sm font-semibold tracking-widest text-fg-dim">Naked VPOCs — Imanes de Precio</span>
        </div>
        {!hasAny && (
          <span className="text-xs text-fg-muted">Acumulando datos...</span>
        )}
      </div>

      <div className="font-mono text-xs">
        {/* Encabezado */}
        <div
          className="grid px-3 py-1 font-semibold tracking-widest border-b border-border text-fg-muted"
          style={{
            gridTemplateColumns: '36px 90px 54px 90px 54px 36px',
          }}
        >
          <span>TF</span>
          <span className="text-right pr-1">VPOC ↑</span>
          <span className="text-right pr-1">Dist</span>
          <span className="text-right pr-1">VPOC ↓</span>
          <span className="text-right pr-1">Dist</span>
          <span className="text-center">N</span>
        </div>

        {rows.map(({ tf, abovePrice, belowPrice, aboveDist, belowDist, aboveBars, belowBars, count }) => {
          const countColor = count > 0 ? 'var(--color-text)' : 'var(--color-text-muted)' 
          return (
            <div
              key={tf}
              className="grid px-3 py-1"
              style={{
                gridTemplateColumns: '36px 90px 54px 90px 54px 36px',
                borderBottom: '1px solid var(--color-border-row)',
              }}
            >
              <span style={{ color: tfColor(tf), fontWeight: 600 }}>{tf}</span>

              {/* Más cercano arriba (resistencia → rojo) */}
              <span
                className="text-right pr-1"
                style={{ color: abovePrice != null ? '#f43f5e' : 'var(--color-text-muted)' }}
                title={aboveBars != null ? `hace ${aboveBars} barras` : ''}
              >
                {abovePrice != null ? `$${fmtPrice(abovePrice)}` : '—'}
              </span>
              <span
                className="text-right pr-1"
                style={{ color: aboveDist != null ? '#f43f5e' : 'var(--color-text-muted)', fontSize: '10px' }}
              >
                {fmtDist(aboveDist)}
              </span>

              {/* Más cercano abajo (soporte → verde) */}
              <span
                className="text-right pr-1"
                style={{ color: belowPrice != null ? '#22c55e' : 'var(--color-text-muted)' }}
                title={belowBars != null ? `hace ${belowBars} barras` : ''}
              >
                {belowPrice != null ? `$${fmtPrice(belowPrice)}` : '—'}
              </span>
              <span
                className="text-right pr-1"
                style={{ color: belowDist != null ? '#22c55e' : 'var(--color-text-muted)', fontSize: '10px' }}
              >
                {fmtDist(belowDist)}
              </span>

              <span className="text-center" style={{ color: countColor }}>{count}</span>
            </div>
          )
        })}
      </div>

      <div className="px-3 py-1 border-t border-border" style={{ color: 'var(--color-text-muted)', fontSize: '10px' }}>
        ↑ resistencia (rojo) · ↓ soporte (verde) · hover sobre precio = barras desde formación · tolerancia ±0,05%
      </div>
    </div>
  )
}
