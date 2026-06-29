import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { tfColor } from '../utils/colors'
import { formatNumber } from '../utils/format'

const TFS = ['5m', '15m', '1h', '4h', '1D']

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
  const of = useStore(useShallow((s) => s.indicators?.orderflow || {}))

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
    <div className="rounded" style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b' }}>
      <div className="px-4 py-2 flex items-center gap-2 justify-between" style={{ borderBottom: '1px solid #1e293b' }}>
        <div className="flex items-center gap-2">
          <div className="w-1 h-4 rounded" style={{ backgroundColor: '#f59e0b' }} />
          <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">Naked VPOCs — Imanes de Precio</span>
        </div>
        {!hasAny && (
          <span className="text-xs" style={{ color: '#475569' }}>Acumulando datos...</span>
        )}
      </div>

      <div className="font-mono text-xs">
        {/* Encabezado */}
        <div
          className="grid px-3 py-1 font-semibold tracking-widest"
          style={{
            gridTemplateColumns: '36px 90px 54px 90px 54px 36px',
            borderBottom: '1px solid #1e293b',
            color: '#475569',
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
          const countColor = count > 0 ? '#e2e8f0' : '#334155'
          return (
            <div
              key={tf}
              className="grid px-3 py-1"
              style={{
                gridTemplateColumns: '36px 90px 54px 90px 54px 36px',
                borderBottom: '1px solid #0d1520',
              }}
            >
              <span style={{ color: tfColor(tf), fontWeight: 600 }}>{tf}</span>

              {/* Más cercano arriba (resistencia → rojo) */}
              <span
                className="text-right pr-1"
                style={{ color: abovePrice != null ? '#f43f5e' : '#334155' }}
                title={aboveBars != null ? `hace ${aboveBars} barras` : ''}
              >
                {abovePrice != null ? `$${fmtPrice(abovePrice)}` : '—'}
              </span>
              <span
                className="text-right pr-1"
                style={{ color: aboveDist != null ? '#f43f5e' : '#334155', fontSize: '10px' }}
              >
                {fmtDist(aboveDist)}
              </span>

              {/* Más cercano abajo (soporte → verde) */}
              <span
                className="text-right pr-1"
                style={{ color: belowPrice != null ? '#22c55e' : '#334155' }}
                title={belowBars != null ? `hace ${belowBars} barras` : ''}
              >
                {belowPrice != null ? `$${fmtPrice(belowPrice)}` : '—'}
              </span>
              <span
                className="text-right pr-1"
                style={{ color: belowDist != null ? '#22c55e' : '#334155', fontSize: '10px' }}
              >
                {fmtDist(belowDist)}
              </span>

              <span className="text-center" style={{ color: countColor }}>{count}</span>
            </div>
          )
        })}
      </div>

      <div className="px-3 py-1" style={{ color: '#334155', fontSize: '10px', borderTop: '1px solid #1e293b' }}>
        ↑ resistencia (rojo) · ↓ soporte (verde) · hover sobre precio = barras desde formación · tolerancia ±0,05%
      </div>
    </div>
  )
}
