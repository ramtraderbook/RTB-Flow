import { useRef, useEffect } from 'react'
import { NavLink } from 'react-router-dom'
import useStore from '../hooks/useStore'
import { formatNumber } from '../utils/format'

function fmtCountdown(seconds) {
  if (!seconds) return '—'
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  const s = Math.floor(seconds % 60)
  return `${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`
}

export default function Header() {
  const price = useStore((s) => s.price)
  const indicators = useStore((s) => s.indicators)
  const connected = useStore((s) => s.connected)
  const prevPrice = useRef(0)
  const general = indicators?.general || {}

  useEffect(() => {
    if (price.last) prevPrice.current = price.last
  }, [price.last])

  const priceColorClass = !prevPrice.current
    ? 'text-[#e2e8f0]'
    : price.last > prevPrice.current
      ? 'text-[#22c55e]'
      : price.last < prevPrice.current
        ? 'text-[#ef4444]'
        : 'text-[#e2e8f0]'

  return (
    <header
      className="fixed top-0 left-0 right-0 z-50 flex items-center justify-between px-5 py-2"
      style={{
        backgroundColor: '#0d1320',
        borderBottom: '1px solid #1e293b',
        height: '62px',
      }}
    >
      {/* Logo + Nav */}
      <div className="flex items-center gap-4 min-w-[220px]">
        <div className="flex items-center gap-2">
          <span className="font-semibold text-base tracking-wider" style={{ color: '#3b82f6' }}>
            RTB-Flow
          </span>
          <span className="text-sm" style={{ color: '#475569' }}>v1.0</span>
        </div>
        <div className="flex items-center" style={{ borderLeft: '1px solid #1e293b', paddingLeft: '12px', gap: '4px' }}>
          <NavLink
            to="/"
            end
            style={({ isActive }) => ({
              color: isActive ? '#22d3ee' : '#6b7280',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'rgba(34,211,238,0.08)' : 'transparent',
              border: isActive ? '1px solid rgba(34,211,238,0.2)' : '1px solid transparent',
              fontFamily: 'monospace',
            })}
          >
            TRADING
          </NavLink>
          <NavLink
            to="/backtest"
            style={({ isActive }) => ({
              color: isActive ? '#a855f7' : '#6b7280',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'rgba(168,85,247,0.08)' : 'transparent',
              border: isActive ? '1px solid rgba(168,85,247,0.2)' : '1px solid transparent',
              fontFamily: 'monospace',
            })}
          >
            BACKTEST
          </NavLink>
          <NavLink
            to="/analysis"
            style={({ isActive }) => ({
              color: isActive ? '#f59e0b' : '#6b7280',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'rgba(245,158,11,0.08)' : 'transparent',
              border: isActive ? '1px solid rgba(245,158,11,0.2)' : '1px solid transparent',
              fontFamily: 'monospace',
            })}
          >
            AI
          </NavLink>
          <NavLink
            to="/generator"
            style={({ isActive }) => ({
              color: isActive ? '#22c55e' : '#6b7280',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'rgba(34,197,94,0.08)' : 'transparent',
              border: isActive ? '1px solid rgba(34,197,94,0.2)' : '1px solid transparent',
              fontFamily: 'monospace',
            })}
          >
            GEN
          </NavLink>
        </div>
      </div>

      {/* Centro: precio */}
      <div className="flex flex-col items-center">
        <div className="flex items-baseline gap-3">
          <span className="text-sm font-medium tracking-widest" style={{ color: '#94a3b8' }}>
            BTCUSDT PERP
          </span>
          <span className={`font-mono font-semibold text-3xl ${priceColorClass}`}>
            {price.last ? formatNumber(price.last, 2) : '—'}
          </span>
        </div>
        <div className="flex items-center gap-5 text-sm font-mono">
          <span style={{ color: '#94a3b8' }}>
            Mark{' '}
            <span style={{ color: '#a78bfa' }}>
              {price.mark ? formatNumber(price.mark, 2) : '—'}
            </span>
          </span>
          <span style={{ color: '#94a3b8', fontSize: '12px' }}>
            Funding: <span style={{ color: general.funding_rate_current >= 0 ? '#22c55e' : '#f43f5e' }}>
              {general.funding_rate_current?.toFixed(4) ?? price.funding_rate?.toFixed(4) ?? '0.0000'}%
            </span>
            {' | '}
            <span style={{ color: '#475569' }}>{fmtCountdown(general.next_funding_countdown_s)}</span>
            {' | '}
            <span style={{ color: '#64748b', fontSize: '10px' }}>
              {general.funding_direction === 'long_pays' ? 'Long paga' :
               general.funding_direction === 'short_pays' ? 'Short paga' : ''}
            </span>
          </span>
        </div>
      </div>

      {/* Derecha: estado conexión */}
      <div className="flex items-center gap-2 min-w-[180px] justify-end">
        {connected ? (
          <>
            <div className="w-2.5 h-2.5 rounded-full" style={{ backgroundColor: '#22c55e' }} />
            <span className="text-sm font-semibold" style={{ color: '#22c55e' }}>LIVE</span>
          </>
        ) : (
          <>
            <div className="blink w-2.5 h-2.5 rounded-full" style={{ backgroundColor: '#ef4444' }} />
            <span className="text-sm font-semibold" style={{ color: '#ef4444' }}>DESCONECTADO</span>
          </>
        )}
      </div>
    </header>
  )
}
