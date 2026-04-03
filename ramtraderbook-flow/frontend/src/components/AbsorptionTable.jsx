import useStore from '../hooks/useStore'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

export default function AbsorptionTable() {
  const indicators = useStore((s) => s.indicators)
  const of = indicators?.orderflow || {}

  const absorptionActive = TIMEFRAMES.some((tf) => of[`absorption_active_${tf}`])

  const rows = TIMEFRAMES.map((tf) => {
    const buy = of[`absorption_buy_${tf}`]
    const sell = of[`absorption_sell_${tf}`]
    const cluster = of[`absorption_buy_cluster_${tf}`]
    return { tf, buy, sell, cluster }
  })

  return (
    <div
      className="rounded"
      style={{
        backgroundColor: '#0d1117',
        border: absorptionActive ? '1px solid #f59e0b' : '1px solid #1e293b',
      }}
    >
      <div className="px-4 py-2 flex items-center gap-2 flex-shrink-0" style={{ borderBottom: '1px solid #1e293b' }}>
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#fb923c' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">ABSORCIÓN</span>
      </div>

      <div className="font-mono text-xs">
        <div
          className="grid px-3 py-1 font-semibold"
          style={{ gridTemplateColumns: '40px 1fr 1fr 90px', borderBottom: '1px solid #1e293b', color: '#475569' }}
        >
          <span>TF</span>
          <span className="text-center">Absrc Compra</span>
          <span className="text-center">Absrc Venta</span>
          <span className="text-center">Cluster P1</span>
        </div>

        {rows.map(({ tf, buy, sell, cluster }) => {
          return (
            <div
              key={tf}
              className="grid px-3 py-1"
              style={{ gridTemplateColumns: '40px 1fr 1fr 90px', borderBottom: '1px solid #0d1520' }}
            >
              <span style={{ color: '#64748b' }}>{tf}</span>

              {/* Absorción Compra */}
              {buy ? (
                <span
                  className="text-center font-semibold"
                  style={{
                    color: '#fff',
                    backgroundColor: 'rgba(59,130,246,0.25)',
                    borderRadius: '3px',
                    padding: '0 4px',
                  }}
                >
                  ACTIVO
                </span>
              ) : (
                <span className="text-center" style={{ color: '#475569' }}>—</span>
              )}

              {/* Absorción Venta */}
              {sell ? (
                <span
                  className="text-center font-semibold"
                  style={{
                    color: '#fff',
                    backgroundColor: 'rgba(244,63,94,0.25)',
                    borderRadius: '3px',
                    padding: '0 4px',
                  }}
                >
                  ACTIVO
                </span>
              ) : (
                <span className="text-center" style={{ color: '#475569' }}>—</span>
              )}

              {/* Cluster P1 */}
              {cluster ? (
                <span
                  className="text-center font-bold"
                  style={{ color: '#f59e0b' }}
                >
                  ACTIVO ●
                </span>
              ) : (
                <span className="text-center" style={{ color: '#475569' }}>—</span>
              )}
            </div>
          )
        })}
      </div>

      {absorptionActive && (
        <div
          className="px-3 py-1 text-xs text-center font-semibold"
          style={{ borderTop: '1px solid #f59e0b', color: '#f59e0b' }}
        >
          Señal Activa
        </div>
      )}
    </div>
  )
}
