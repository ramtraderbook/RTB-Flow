import { useEffect, useState } from 'react'
import { NavLink } from 'react-router-dom'
import useStore from '../hooks/useStore'
import { useShallow } from 'zustand/react/shallow'
import { formatNumber } from '../utils/format'
import AlertsMenu from './alerts/AlertsMenu'
import LayoutPresetSelector from './LayoutPresetSelector'
import { WorkspaceModeToggleButton, WorkspaceResetButton } from './WorkspaceControls'
import { pickByPrefix } from '../utils/selectors'
import { getAppProfile } from '../config/appProfile'

const HEARTBEAT_STALE_TIMEOUT = 60000
const MARKET_DATA_STALE_TIMEOUT = 90000

function fmtAge(ms) {
  if (!Number.isFinite(ms)) return '—'
  if (ms < 1000) return '<1s'
  return `${Math.floor(ms / 1000)}s`
}

function fmtCountdown(seconds) {
  if (!seconds) return '—'
  const h = Math.floor(seconds / 3600)
  const m = Math.floor((seconds % 3600) / 60)
  const s = Math.floor(seconds % 60)
  return `${String(h).padStart(2,'0')}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`
}

// Lee funding_rate_current, funding_direction y next_funding_countdown_s (OJO:
// este último NO empieza con 'funding_' sino con 'next_funding_' — por eso el
// segundo prefijo es obligatorio, no redundante).
const HEADER_GENERAL_PREFIXES = ['funding_', 'next_funding_']

export default function Header() {
  const profile = getAppProfile()
  const price = useStore((s) => s.price)
  const general = useStore(useShallow((s) => pickByPrefix(s.indicators?.general || {}, HEADER_GENERAL_PREFIXES)))
  const indicatorSource = useStore((s) => s.indicatorSource)
  const nodeStale = indicatorSource?.mode === 'node' && !indicatorSource.fresh
  const connected = useStore((s) => s.connected)
  const connectedAt = useStore((s) => s.connectedAt)
  const lastHeartbeatAt = useStore((s) => s.lastHeartbeatAt)
  const lastMarketDataAt = useStore((s) => s.lastMarketDataAt)
  const [nowTs, setNowTs] = useState(() => Date.now())

  useEffect(() => {
    const timer = setInterval(() => setNowTs(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])

  const status = (() => {
    const heartbeatRef = lastHeartbeatAt || connectedAt
    const heartbeatAgeMs = connected && heartbeatRef ? nowTs - heartbeatRef : Number.POSITIVE_INFINITY
    const heartbeatFresh = connected && heartbeatAgeMs <= HEARTBEAT_STALE_TIMEOUT

    const marketRef = lastMarketDataAt || connectedAt
    const marketAgeMs = connected && marketRef ? nowTs - marketRef : Number.POSITIVE_INFINITY
    const marketFresh = connected && marketAgeMs <= MARKET_DATA_STALE_TIMEOUT

    if (!connected) {
      // `connected` is the live-data WebSocket only. REST (generator, backtest,
      // config, etc.) is independent and may be fully operational while this is
      // down — so do NOT claim the whole backend is unreachable.
      return { label: 'WS OFFLINE', color: '#ef4444', dot: '#ef4444', detail: 'Datos en vivo (WS) desconectados · REST independiente' }
    }
    if (!marketFresh && !heartbeatFresh) {
      return {
        label: 'WS STALE',
        color: '#ef4444',
        dot: '#ef4444',
        detail: `Ping ${fmtAge(heartbeatAgeMs)} · Feed ${fmtAge(marketAgeMs)}`,
      }
    }
    if (!marketFresh) {
      return {
        label: 'DATA STALE',
        color: '#f59e0b',
        dot: '#f59e0b',
        detail: `HB ${fmtAge(heartbeatAgeMs)} · Feed ${fmtAge(marketAgeMs)}`,
      }
    }
    if (!heartbeatFresh) {
      return {
        label: 'HEARTBEAT STALE',
        color: '#f59e0b',
        dot: '#f59e0b',
        detail: `Ping ${fmtAge(heartbeatAgeMs)} · Feed ${fmtAge(marketAgeMs)}`,
      }
    }
    return { label: 'LIVE', color: '#22c55e', dot: '#22c55e', detail: `HB ${fmtAge(heartbeatAgeMs)} · Feed ${fmtAge(marketAgeMs)}` }
  })()

  return (
    <header
      className="fixed top-0 left-0 right-0 z-50 flex items-center justify-between px-5 py-2 border-b border-border h-[62px]"
      style={{ backgroundColor: 'var(--color-panel)' }}
    >
      {/* Logo + Nav */}
      <div className="flex min-w-[120px] flex-1 items-center gap-4 lg:min-w-[180px]">
        <div className="flex shrink-0 items-center gap-2 whitespace-nowrap">
          <span className="font-semibold text-base tracking-wider" style={{ color: 'var(--color-text)' }}>
            RTB-Flow
          </span>
          <span className="hidden text-sm lg:inline" style={{ color: 'var(--color-text-secondary)' }}>v1.0</span>
        </div>
        <nav aria-label="Principal" className="flex min-w-0 items-center overflow-x-auto whitespace-nowrap" style={{ borderLeft: '1px solid var(--color-border)', paddingLeft: '12px', gap: '4px' }}>
          {profile !== 'lab' && <NavLink
            to="/"
            end
            style={({ isActive }) => ({
              color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'var(--color-primary-wash)' : 'transparent',
              border: '1px solid transparent',
              ['--nav-border-color' as string]: isActive ? 'var(--color-primary)' : 'transparent',
              borderColor: 'var(--nav-border-color)',
              fontFamily: 'monospace',
            })}
          >
            TRADING
          </NavLink>}
          <NavLink
            to="/modelo"
            style={({ isActive }) => ({
              color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'var(--color-primary-wash)' : 'transparent',
              border: '1px solid transparent',
              ['--nav-border-color' as string]: isActive ? 'var(--color-primary)' : 'transparent',
              borderColor: 'var(--nav-border-color)',
              fontFamily: 'monospace',
            })}
          >
            MODELO
          </NavLink>
          {profile !== 'data' && <>
          <NavLink
            to="/analysis"
            style={({ isActive }) => ({
              color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'var(--color-primary-wash)' : 'transparent',
              border: '1px solid transparent',
              ['--nav-border-color' as string]: isActive ? 'var(--color-primary)' : 'transparent',
              borderColor: 'var(--nav-border-color)',
              fontFamily: 'monospace',
            })}
          >
            AI
          </NavLink>
          <NavLink
            to="/generator"
            style={({ isActive }) => ({
              color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'var(--color-primary-wash)' : 'transparent',
              border: '1px solid transparent',
              ['--nav-border-color' as string]: isActive ? 'var(--color-primary)' : 'transparent',
              borderColor: 'var(--nav-border-color)',
              fontFamily: 'monospace',
            })}
          >
            GEN
          </NavLink>
          <NavLink
            to="/indicator-cache"
            style={({ isActive }) => ({
              color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'var(--color-primary-wash)' : 'transparent',
              border: '1px solid transparent',
              ['--nav-border-color' as string]: isActive ? 'var(--color-primary)' : 'transparent',
              borderColor: 'var(--nav-border-color)',
              fontFamily: 'monospace',
            })}
          >
            CACHE
          </NavLink>
          <NavLink
            to="/nautilus"
            end
            style={({ isActive }) => ({
              color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'var(--color-primary-wash)' : 'transparent',
              border: '1px solid transparent',
              ['--nav-border-color' as string]: isActive ? 'var(--color-primary)' : 'transparent',
              borderColor: 'var(--nav-border-color)',
              fontFamily: 'monospace',
            })}
          >
            NAUTILUS
          </NavLink>
          <NavLink
            to="/nautilus/live"
            style={({ isActive }) => ({
              color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'var(--color-primary-wash)' : 'transparent',
              border: '1px solid transparent',
              ['--nav-border-color' as string]: isActive ? 'var(--color-primary)' : 'transparent',
              borderColor: 'var(--nav-border-color)',
              fontFamily: 'monospace',
            })}
          >
            LIVE
          </NavLink>
          <NavLink
            to="/nautilus/compare"
            style={({ isActive }) => ({
              color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'var(--color-primary-wash)' : 'transparent',
              border: '1px solid transparent',
              ['--nav-border-color' as string]: isActive ? 'var(--color-primary)' : 'transparent',
              borderColor: 'var(--nav-border-color)',
              fontFamily: 'monospace',
            })}
          >
            COMPARE
          </NavLink>
          <NavLink
            to="/robustness"
            style={({ isActive }) => ({
              color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'var(--color-primary-wash)' : 'transparent',
              border: '1px solid transparent',
              ['--nav-border-color' as string]: isActive ? 'var(--color-primary)' : 'transparent',
              borderColor: 'var(--nav-border-color)',
              fontFamily: 'monospace',
            })}
          >
            ROBUSTNESS
          </NavLink>
          <NavLink
            to="/setup-probability"
            style={({ isActive }) => ({
              color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'var(--color-primary-wash)' : 'transparent',
              border: '1px solid transparent',
              ['--nav-border-color' as string]: isActive ? 'var(--color-primary)' : 'transparent',
              borderColor: 'var(--nav-border-color)',
              fontFamily: 'monospace',
            })}
          >
            PROBABILIDAD
          </NavLink>
          <NavLink
            to="/fleet"
            style={({ isActive }) => ({
              color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'var(--color-primary-wash)' : 'transparent',
              border: '1px solid transparent',
              ['--nav-border-color' as string]: isActive ? 'var(--color-primary)' : 'transparent',
              borderColor: 'var(--nav-border-color)',
              fontFamily: 'monospace',
            })}
          >
            FLEET
          </NavLink>
          <NavLink
            to="/campaigns"
            style={({ isActive }) => ({
              color: isActive ? 'var(--color-text)' : 'var(--color-text-secondary)',
              fontWeight: isActive ? '700' : '400',
              textDecoration: 'none',
              fontSize: '11px',
              letterSpacing: '0.08em',
              padding: '3px 8px',
              borderRadius: '4px',
              background: isActive ? 'var(--color-primary-wash)' : 'transparent',
              border: '1px solid transparent',
              ['--nav-border-color' as string]: isActive ? 'var(--color-primary)' : 'transparent',
              borderColor: 'var(--nav-border-color)',
              fontFamily: 'monospace',
            })}
          >
            CAMPAIGNS
          </NavLink>
          </>}
        </nav>
      </div>

      {/* Centro: precio */}
      <div data-header-market className="flex shrink-0 flex-col items-center px-3">
        <div className="flex items-baseline gap-3">
          <span className="hidden text-sm font-medium tracking-widest text-fg-dim lg:inline">
            BTCUSDT PERP
          </span>
            <span className="font-mono font-semibold text-2xl text-fg xl:text-3xl">
            {price.last ? formatNumber(price.last, 2) : '—'}
          </span>
        </div>
        <div className="flex items-center gap-5 text-sm font-mono">
          <span className="text-fg-dim">
            Mark{' '}
            <span className="text-tf-4h">
              {price.mark ? formatNumber(price.mark, 2) : '—'}
            </span>
          </span>
          <span className="hidden text-fg-dim text-xs lg:inline" style={{ opacity: nodeStale ? 0.55 : 1, transition: 'opacity 0.3s ease' }}>
            Funding: <span style={{ color: general.funding_rate_current >= 0 ? '#22c55e' : '#f43f5e' }}>
              {nodeStale ? '—' : general.funding_rate_current != null ? formatNumber(general.funding_rate_current, 4) : price.funding_rate != null ? formatNumber(price.funding_rate, 4) : '0,0000'}%
            </span>
            <span className="hidden xl:inline">
              {' | '}
              <span style={{ color: 'var(--color-text-muted)' }}>{fmtCountdown(general.next_funding_countdown_s)}</span>
              {' | '}
              <span style={{ color: 'var(--color-text-muted)', fontSize: '10px' }}>
                {general.funding_direction === 'long_pays' ? 'Long paga' :
                 general.funding_direction === 'short_pays' ? 'Short paga' : ''}
              </span>
            </span>
          </span>
        </div>
      </div>

      {/* Derecha: alertas + estado conexión */}
      <div className="flex shrink-0 items-center gap-3 justify-end">
        {indicatorSource?.mode === 'node' && (
          <span className="font-mono text-[10px]" style={{ color: nodeStale ? '#f59e0b' : '#22c55e' }}>
            {nodeStale ? `Indicadores sin actualizar (${indicatorSource.age_ms == null ? '—' : fmtAge(indicatorSource.age_ms)})` : 'Indicadores: Motor Rust'}
          </span>
        )}
        {/* Keep the Trading controls reachable regardless of the active layout preset. */}
        {profile !== 'lab' && (
          <>
            <WorkspaceModeToggleButton />
            <WorkspaceResetButton />
            <LayoutPresetSelector />
            <AlertsMenu />
          </>
        )}
        <div className="flex flex-col items-end leading-tight">
          <div className="flex items-center gap-2">
            <div className={`w-2.5 h-2.5 rounded-full ${status.label !== 'LIVE' ? 'blink' : ''}`} style={{ backgroundColor: status.dot }} />
            <span className="text-sm font-semibold" style={{ color: status.color }}>{status.label}</span>
          </div>
          <span className="hidden text-[10px] uppercase tracking-[0.18em] lg:block" style={{ color: 'var(--color-text-muted)' }}>{status.detail}</span>
        </div>
      </div>
    </header>
  )
}
