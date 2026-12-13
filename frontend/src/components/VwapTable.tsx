import useStore from '../hooks/useStore'
import { formatNumber } from '../utils/format'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

export default function VwapTable() {
  const metrics = useStore((s) => s.metrics)
  const currentPrice = useStore((s) => s.price.last)

  return (
    <div
      className="rounded bg-panel border border-border"
    >
      <div
        className="px-4 py-2 flex items-center gap-2 border-b border-border"
      >
        <div className="w-1 h-4 rounded" style={{ backgroundColor: '#a78bfa' }} />
        <span className="text-sm font-semibold tracking-widest text-fg-dim">
          VWAP
        </span>
      </div>
      <table className="w-full font-mono text-sm">
        <thead>
          <tr className="border-b border-border">
            {['TF', 'VWAP', 'Precio', 'Desviación'].map((h) => (
              <th
                key={h}
                className="px-4 py-2 text-left font-medium text-fg-muted"
              >
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {TIMEFRAMES.map((tf, i) => {
            const m: Record<string, any> = metrics[tf] || {}
            const vwap = m.vwap || 0
            const price = currentPrice || 0
            const dev = vwap > 0 ? ((price - vwap) / vwap) * 100 : 0
            const devPrefix = dev >= 0 ? '+' : ''
            const devColor = dev >= 0 ? 'text-[#22c55e]' : 'text-[#ef4444]'
            const devArrow = dev >= 0 ? '↑' : '↓'

            return (
              <tr
                key={tf}
                className="border-b border-border"
                style={{
                  backgroundColor: i % 2 === 1 ? 'var(--color-row-alt)' : 'transparent',
                }}
              >
                <td className="px-4 py-2 font-semibold text-fg-dim">
                  {tf}
                </td>
                <td className="px-4 py-2" style={{ color: '#a78bfa' }}>
                  {vwap > 0 ? formatNumber(vwap, 2) : '—'}
                </td>
                <td className="px-4 py-2 text-fg">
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
