import useStore from '../hooks/useStore'
import { formatNumber } from '../utils/format'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

export default function VwapTable() {
  const metrics = useStore((s) => s.metrics)
  const currentPrice = useStore((s) => s.price.last)

  return (
    <div
      className="rounded"
      style={{ backgroundColor: '#111827', border: '1px solid #1e293b' }}
    >
      <div
        className="px-4 py-2 flex items-center gap-2"
        style={{ borderBottom: '1px solid #1e293b' }}
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#a78bfa' }} />
        <span className="text-sm font-semibold tracking-widest text-[#94a3b8]">
          VWAP
        </span>
      </div>
      <table className="w-full font-mono text-sm">
        <thead>
          <tr style={{ borderBottom: '1px solid #1e293b' }}>
            {['TF', 'VWAP', 'Precio', 'Desviación'].map((h) => (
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
            const vwap = m.vwap || 0
            const price = currentPrice || 0
            const dev = vwap > 0 ? ((price - vwap) / vwap) * 100 : 0
            const devPrefix = dev >= 0 ? '+' : ''
            const devColor = dev >= 0 ? 'text-[#22c55e]' : 'text-[#ef4444]'
            const devArrow = dev >= 0 ? '↑' : '↓'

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
                <td className="px-4 py-2" style={{ color: '#a78bfa' }}>
                  {vwap > 0 ? formatNumber(vwap, 2) : '—'}
                </td>
                <td className="px-4 py-2 text-[#e2e8f0]">
                  {price > 0 ? formatNumber(price, 2) : '—'}
                </td>
                <td className={`px-4 py-2 font-semibold ${devColor}`}>
                  {vwap > 0 ? `${devArrow} ${devPrefix}${formatNumber(dev, 4)}%` : '—'}
                </td>
              </tr>
            )
          })}
        </tbody>
      </table>
    </div>
  )
}
