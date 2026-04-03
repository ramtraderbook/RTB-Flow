import useStore from '../hooks/useStore'

function fmtPrice(val) {
  if (!val) return '—'
  return val.toLocaleString('en-US', { minimumFractionDigits: 0, maximumFractionDigits: 0 })
}

function fmtBTC(val) {
  if (!val && val !== 0) return '—'
  const abs = Math.abs(val)
  if (abs >= 1000) return `${(val / 1000).toFixed(1)}K`
  return val.toFixed(2)
}

function fmtPct(val) {
  if (val === null || val === undefined) return '—'
  return `${val.toFixed(2)}%`
}

function ZoneSection({ title, zones, longSide }) {
  // longSide: true = compradores atrapados (en pérdida si precio bajó) → orange/red
  //           false = vendedores atrapados (en pérdida si precio subió) → green
  const titleColor = longSide ? '#f97316' : '#22c55e'
  const priceColor = longSide ? '#f97316' : '#22c55e'

  const sorted = [...(zones || [])]
    .sort((a, b) => (b.loss_pct ?? 0) - (a.loss_pct ?? 0))
    .slice(0, 5)

  return (
    <div>
      <div
        className="px-3 py-1 text-xs font-semibold"
        style={{ color: titleColor, backgroundColor: '#111827', borderBottom: '1px solid #1e293b' }}
      >
        {title}
      </div>
      {sorted.length === 0 ? (
        <div className="px-3 py-2 text-xs" style={{ color: '#475569' }}>Sin zonas</div>
      ) : (
        sorted.map((zone, i) => (
          <div
            key={i}
            className="grid px-3 py-1"
            style={{ gridTemplateColumns: '90px 70px 60px 60px', borderBottom: '1px solid #0d1520' }}
          >
            <span className="font-mono text-xs" style={{ color: priceColor }}>{fmtPrice(zone.price)}</span>
            <span className="text-right pr-2 font-mono text-xs" style={{ color: '#94a3b8' }}>{fmtBTC(zone.volume)}</span>
            <span className="text-right pr-2 text-xs" style={{ color: '#64748b' }}>{zone.bars_ago != null ? `${zone.bars_ago}b` : '—'}</span>
            <span className="text-right text-xs font-semibold" style={{ color: '#ef4444' }}>{fmtPct(zone.loss_pct)}</span>
          </div>
        ))
      )}
    </div>
  )
}

export default function TrappedTradersTable() {
  const indicators = useStore((s) => s.indicators)
  const of = indicators?.orderflow || {}

  const longsZones = of['trapped_longs_zones'] || []
  const shortsZones = of['trapped_shorts_zones'] || []

  const hasData = longsZones.length > 0 || shortsZones.length > 0

  return (
    <div className="rounded" style={{ backgroundColor: '#0d1117', border: '1px solid #1e293b' }}>
      <div className="px-4 py-2 flex items-center gap-2 flex-shrink-0" style={{ borderBottom: '1px solid #1e293b' }}>
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#8b5cf6' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">TRADERS ATRAPADOS</span>
      </div>

      {!hasData ? (
        <div className="px-4 py-3 text-xs text-center" style={{ color: '#475569' }}>
          Sin traders atrapados detectados
        </div>
      ) : (
        <div className="font-mono text-xs">
          <div
            className="grid px-3 py-1"
            style={{ gridTemplateColumns: '90px 70px 60px 60px', borderBottom: '1px solid #1e293b', color: '#475569', fontSize: '10px' }}
          >
            <span>Precio</span>
            <span className="text-right pr-2">Volumen</span>
            <span className="text-right pr-2">Barras</span>
            <span className="text-right">Pérdida%</span>
          </div>

          <ZoneSection title="Compradores Atrapados" zones={longsZones} longSide={true} />
          <ZoneSection title="Vendedores Atrapados" zones={shortsZones} longSide={false} />
        </div>
      )}
    </div>
  )
}
