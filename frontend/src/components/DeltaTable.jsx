import useStore from '../hooks/useStore'
import { formatNumber } from '../utils/format'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

function getSesgo(delta, buyVol, sellVol) {
  const total = buyVol + sellVol
  if (total === 0) return 'NEUTRAL'
  if (Math.abs(delta) < total * 0.1) return 'NEUTRAL'
  return delta > 0 ? 'COMPRAS' : 'VENTAS'
}

function sesgoColor(sesgo) {
  if (sesgo === 'COMPRAS') return 'text-[#22c55e]'
  if (sesgo === 'VENTAS') return 'text-[#ef4444]'
  return 'text-[#94a3b8]'
}

function deltaColor(val) {
  if (val > 0) return 'text-[#22c55e]'
  if (val < 0) return 'text-[#ef4444]'
  return 'text-[#e2e8f0]'
}

export default function DeltaTable() {
  const metrics = useStore((s) => s.metrics)

  return (
    <div
      className="rounded"
      style={{ backgroundColor: '#111827', border: '1px solid #1e293b' }}
    >
      <div
        className="px-4 py-2 flex items-center gap-2"
        style={{ borderBottom: '1px solid #1e293b' }}
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#3b82f6' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">
          DELTA
        </span>
      </div>
      <table className="w-full font-mono text-sm">
        <thead>
          <tr style={{ borderBottom: '1px solid #1e293b' }}>
            {['TF', 'Delta', 'Delta Acum.', 'Vol Compra', 'Vol Venta', 'Sesgo'].map((h) => (
              <th
                key={h}
                className="px-4 py-2 text-left font-medium"
                style={{ color: '#475569' }}
              >
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {TIMEFRAMES.map((tf, i) => {
            const m = metrics[tf] || {}
            const sesgo = getSesgo(m.delta, m.buy_vol, m.sell_vol)
            return (
              <tr
                key={tf}
                style={{
                  backgroundColor: i % 2 === 1 ? '#1a2332' : 'transparent',
                  borderBottom: '1px solid #1e293b',
                }}
              >
                <td className="px-4 py-2 font-semibold" style={{ color: '#94a3b8' }}>
                  {tf}
                </td>
                <td className={`px-4 py-2 ${deltaColor(m.delta)}`}>
                  {formatNumber(m.delta, 4)}
                </td>
                <td className={`px-4 py-2 ${deltaColor(m.delta_cumulative)}`}>
                  {formatNumber(m.delta_cumulative, 4)}
                </td>
                <td className="px-4 py-2 text-[#22c55e]">
                  {formatNumber(m.buy_vol, 4)}
                </td>
                <td className="px-4 py-2 text-[#ef4444]">
                  {formatNumber(m.sell_vol, 4)}
                </td>
                <td className={`px-4 py-2 font-semibold ${sesgoColor(sesgo)}`}>
                  {sesgo}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
