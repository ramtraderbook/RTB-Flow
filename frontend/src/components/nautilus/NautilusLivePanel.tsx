/**
 * NautilusLivePanel — Main live engine monitoring panel (MVP-Pro).
 *
 * Layout (3 zones):
 *   TOP    — StatusBar + RollingMetricsBar
 *   MIDDLE — OHLCChart (full width) | PositionCard + EquityCard | IndicatorsGrid
 *   BOTTOM — Tabs: Trades (TradesDetailTable) / Signals (SignalLog)
 *
 * Sub-components preserved from MVP:
 *   StatusBar, PositionCard, EquityCard, IndicatorsGrid
 *
 * New sub-components (Fase 6.1c):
 *   RollingMetricsBar, TradesDetailTable, SignalLog, OHLCChart
 */
import { useMemo, useState, useEffect, useRef } from 'react'
import useNautilusLive from '../../hooks/useNautilusLive'
import useNautilusSessionState from '../../hooks/useNautilusSessionState'
import useLiveApiToken, { UNAUTHORIZED_MESSAGE } from '../../hooks/useLiveApiToken'
import useClearDiagnostic from '../../hooks/useClearDiagnostic'
import EquityCurveChart from '../generator/EquityCurveChart'
import RollingMetricsBar from './RollingMetricsBar'
import TradesDetailTable from './TradesDetailTable'
import SignalLog from './SignalLog'
import OHLCChart from './OHLCChart'
import ControlBar from './ControlBar'
import ModeSelector, { type CockpitMode } from './ModeSelector'
import FlattenAllButton from './FlattenAllButton'
import ExecutionGatePanel from './ExecutionGatePanel'
import AccountStatusPanel from './AccountStatusPanel'
import RiskLimitConfig from './RiskLimitConfig'
import LiveApiTokenInput from './LiveApiTokenInput'
import { formatNumber, formatUSD, formatRelativeAge } from '../../utils/format'

// ── Shared styles ──────────────────────────────────────────────────────────────

const CARD = {
  background: 'var(--color-panel-alt)',
  border: '1px solid var(--color-border)',
  borderRadius: 6,
  padding: '12px 14px',
}

const LABEL = { color: 'var(--color-text-muted)', fontSize: 11, fontFamily: 'monospace', letterSpacing: '0.06em' }
const VALUE = { color: 'var(--color-fg)', fontSize: 13, fontFamily: 'monospace', fontWeight: 600 }

function fmtUptime(s: any) {
  if (!s && s !== 0) return '—'
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = Math.floor(s % 60)
  if (h > 0) return `${h}h ${String(m).padStart(2, '0')}m`
  if (m > 0) return `${m}m ${String(sec).padStart(2, '0')}s`
  return `${sec}s`
}

function fmtTs(ms: any) {
  if (!ms) return '—'
  return new Intl.DateTimeFormat('es-AR', {
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }).format(new Date(ms))
}

function pnlColor(val: any) {
  if (val === null || val === undefined || isNaN(val)) return '#94a3b8'
  return val >= 0 ? '#22c55e' : '#f43f5e'
}

// ── StatusBar ──────────────────────────────────────────────────────────────────

function StatusBar({ state, isConnected }: { state: any; isConnected: boolean }) {
  if (!isConnected) {
    return (
      <div style={{ ...CARD, display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
        <div style={{ width: 10, height: 10, borderRadius: '50%', background: '#94a3b8' }} />
        <span className="text-fg-muted" style={{ fontFamily: 'monospace', fontSize: 12, letterSpacing: '0.1em' }}>
          CONNECTING...
        </span>
      </div>
    )
  }

  if (!state || state.status === 'offline') {
    return (
      <div style={{ ...CARD, display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8, borderColor: '#374151' }}>
        <div style={{ width: 10, height: 10, borderRadius: '50%', background: '#ef4444' }} />
        <span style={{ color: '#ef4444', fontFamily: 'monospace', fontSize: 12, letterSpacing: '0.1em', fontWeight: 700 }}>
          ENGINE OFFLINE
        </span>
      </div>
    )
  }

  // "reconciliation_refused" (and any other diagnostic status that is NOT an
  // alive state) must NEVER render the confident green "LIVE" state — this is
  // the mainnet arm-refusal diagnostic snapshot (top-level status/reason, no
  // node ever ran). Alive states are ONLY "running" and "exit_wedged"
  // (JD C1 — a real refusal must not render green "LIVE").
  const ALIVE_STATUSES = ['running', 'exit_wedged']
  if (!ALIVE_STATUSES.includes(state.status)) {
    const isRefused = state.status === 'reconciliation_refused'
    return (
      <div style={{ ...CARD, display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8, borderColor: '#7f1d1d' }}>
        <div style={{ width: 10, height: 10, borderRadius: '50%', background: '#ef4444' }} />
        <span style={{ color: '#ef4444', fontFamily: 'monospace', fontSize: 12, letterSpacing: '0.1em', fontWeight: 700 }}>
          {isRefused ? 'ARM REFUSED — node exited' : `NOT LIVE (${state.status ?? 'unknown'})`}
        </span>
      </div>
    )
  }

  const mode = state.mode === 'paper' ? 'PAPER' : state.mode === 'testnet' ? 'TESTNET' : state.mode === 'mainnet' ? 'MAINNET' : 'UNKNOWN'
  // MAINNET is real capital — always danger-red, never green (JD regression
  // fix, ui-operator-contract "Danger State Styling"). TESTNET stays amber.
  // PAPER has no real capital at risk — neutral/safe green, never red/amber
  // (paso8-real-execution-cockpit Finding 2: a running paper session must not
  // show danger styling). UNKNOWN mode (T1) must render neutrally — NEVER
  // fall back to the scary MAINNET label when the mode is simply not
  // reported yet.
  const modeColor = state.mode === 'paper' ? '#22c55e' : state.mode === 'testnet' ? '#f59e0b' : state.mode === 'mainnet' ? '#ef4444' : '#94a3b8'

  // JD round-2 NEW-2: exit_wedged is ALIVE (node kept running deliberately —
  // see ExitWedgedAlert) but is NOT "everything fine". Rendering the same
  // confident green pulsing "LIVE" dot/label here would contradict the red
  // ExitWedgedAlert banner right above it — a mixed signal an operator could
  // misread as "the wedge banner is stale, the status bar says all clear".
  // Use amber, not green, and label it distinctly while the panel stays alive.
  const isWedged = state.status === 'exit_wedged'
  const dotColor = isWedged ? '#f59e0b' : '#22c55e'
  const liveLabel = isWedged ? 'LIVE (WEDGED)' : 'LIVE'

  return (
    <div style={{ ...CARD, display: 'flex', alignItems: 'center', gap: 14, marginBottom: 8, flexWrap: 'wrap' }}>
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <div style={{
          width: 10, height: 10, borderRadius: '50%', background: dotColor,
          boxShadow: `0 0 6px ${dotColor}`,
        }} />
        <span style={{ color: dotColor, fontFamily: 'monospace', fontSize: 12, letterSpacing: '0.1em', fontWeight: 700 }}>
          {liveLabel}
        </span>
      </div>
      <span className="text-fg-dim" style={{ fontFamily: 'monospace', fontSize: 11 }}>
        strategy: <span className="text-fg" style={{ fontWeight: 600 }}>{state.strategy}</span>
      </span>
      <span style={{ color: modeColor, fontFamily: 'monospace', fontSize: 11, fontWeight: 600 }}>{mode}</span>
      <span className="text-fg-muted" style={{ fontFamily: 'monospace', fontSize: 11 }}>
        uptime: <span className="text-fg-dim">{fmtUptime(state.uptime_s)}</span>
      </span>
      <span className="text-fg-muted" style={{ fontFamily: 'monospace', fontSize: 11 }}>
        last hb: <span className="text-fg-dim">{fmtTs(state.heartbeat_ts)}</span>
      </span>
      <span className="text-fg-muted" style={{ fontFamily: 'monospace', fontSize: 11, marginLeft: 'auto' }}>
        trades: <span style={{ color: '#a78bfa', fontWeight: 600 }}>{(state.trade_history ?? state.recent_trades ?? []).length}</span>
        {' · '}
        signals: <span style={{ color: '#93c5fd', fontWeight: 600 }}>{(state.signal_log ?? []).length}</span>
      </span>
    </div>
  )
}

// ── PositionCard ───────────────────────────────────────────────────────────────

function PositionCard({ state }: { state: any }) {
  const pos = state?.position

  if (!pos) {
    return (
      <div style={{ ...CARD, marginBottom: 8 }}>
        <div style={{ ...LABEL, marginBottom: 6 }}>POSITION</div>
        <div style={{ color: 'var(--color-text-muted)', fontFamily: 'monospace', fontSize: 16, fontWeight: 700, letterSpacing: '0.1em' }}>
          FLAT
        </div>
      </div>
    )
  }

  const sideColor = pos.side?.toUpperCase() === 'LONG' ? '#22c55e' : '#f43f5e'

  return (
    <div style={{ ...CARD, marginBottom: 8 }}>
      <div style={{ ...LABEL, marginBottom: 8 }}>POSITION</div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px 24px', alignItems: 'flex-start' }}>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>SIDE</div>
          <div style={{ color: sideColor, fontFamily: 'monospace', fontSize: 16, fontWeight: 700 }}>
            {pos.side?.toUpperCase() ?? '—'}
          </div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>ENTRY</div>
          <div style={VALUE}>{formatNumber(pos.entry_price, 2)}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>SIZE (USDT)</div>
          <div style={VALUE}>{formatNumber(pos.size_usdt, 2)}</div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>UNREAL. PnL</div>
          <div style={{ ...VALUE, color: pnlColor(pos.unrealized_pnl) }}>
            {pos.unrealized_pnl >= 0 ? '+' : ''}{formatNumber(pos.unrealized_pnl, 2)} USDT
          </div>
        </div>
        <div>
          <div style={{ ...LABEL, fontSize: 10 }}>OPEN SINCE</div>
          <div style={VALUE}>{fmtTs(pos.entry_time_ms)}</div>
        </div>
      </div>
    </div>
  )
}

// ── EquityCard ─────────────────────────────────────────────────────────────────

function EquityCard({ state }: { state: any }) {
  const curve = useMemo(() => state?.equity_history ?? [], [state])
  const capital = state?.capital ?? null
  const pnlPct = state?.pnl_pct ?? null
  const pnlTotal = state?.pnl_total ?? null

  return (
    <div style={{ ...CARD, marginBottom: 8 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
        <div style={LABEL}>EQUITY</div>
        <div style={{ display: 'flex', gap: 16, alignItems: 'center' }}>
          {capital !== null && (
            <span style={{ ...VALUE, fontSize: 15 }}>{formatUSD(capital)}</span>
          )}
          {pnlTotal !== null && (
            <span style={{ fontFamily: 'monospace', fontSize: 12, color: pnlColor(pnlTotal) }}>
              {pnlTotal >= 0 ? '+' : ''}{formatNumber(pnlTotal, 2)}
            </span>
          )}
          {pnlPct !== null && (
            <span style={{ fontFamily: 'monospace', fontSize: 13, fontWeight: 600, color: pnlColor(pnlPct) }}>
              {pnlPct >= 0 ? '+' : ''}{formatNumber(pnlPct, 2)}%
            </span>
          )}
        </div>
      </div>
      <EquityCurveChart curve={curve} />
    </div>
  )
}

// ── IndicatorsGrid ─────────────────────────────────────────────────────────────

const INDICATOR_LABELS: Record<string, string> = {
  ohlcv_close: 'Price',
  ohlcv_high: 'High',
  ohlcv_low: 'Low',
  vwap_session: 'VWAP Session',
  vwap_session_tap: 'VWAP Tap',
  vwap_weekly: 'VWAP Weekly',
  cvd_5m: 'CVD 5m',
  cvd_15m: 'CVD 15m',
  cvd_4h: 'CVD 4h',
  delta_net_5m: 'Delta 5m',
  delta_net_15m: 'Delta 15m',
  rsi_5m: 'RSI 5m',
  rsi_4h: 'RSI 4h',
  atr_5m: 'ATR 5m',
  vah_4h: 'VAH 4h',
  val_4h: 'VAL 4h',
  vpoc_4h: 'VPOC 4h',
  footprint_vpoc_4h: 'FP VPOC 4h',
  oi_current: 'OI',
  oi_trend_4h: 'OI Trend 4h',
}

function fmtIndicator(key: string, val: any) {
  if (val === null || val === undefined) return '—'
  if (typeof val === 'string') return val
  const n = parseFloat(val)
  if (isNaN(n)) return String(val)
  if (key.startsWith('rsi')) return formatNumber(n, 1)
  if (key.startsWith('atr')) return formatNumber(n, 2)
  if (key.startsWith('cvd') || key.startsWith('delta')) {
    return (n >= 0 ? '+' : '') + formatNumber(n, 2)
  }
  if (key === 'oi_current') return formatNumber(n / 1e6, 2) + 'M'
  return formatNumber(n, 2)
}

function indicatorColor(key: string, val: any) {
  if (val === null || val === undefined || typeof val === 'string') return 'var(--color-text)'
  const n = parseFloat(val)
  if (isNaN(n)) return 'var(--color-text)'
  if (key.startsWith('cvd') || key.startsWith('delta')) return n >= 0 ? '#22c55e' : '#f43f5e'
  if (key.startsWith('rsi')) {
    if (n >= 70) return '#f43f5e'
    if (n <= 30) return '#22c55e'
  }
  return 'var(--color-text)'
}

function IndicatorsGrid({ state }: { state: any }) {
  const indicators = state?.indicators ?? {}
  const keys = Object.keys(INDICATOR_LABELS)

  return (
    <div style={{ ...CARD, marginBottom: 8 }}>
      <div style={{ ...LABEL, marginBottom: 10 }}>INDICATORS</div>
      <div style={{
        display: 'grid',
        gridTemplateColumns: 'repeat(auto-fill, minmax(160px, 1fr))',
        gap: '8px 16px',
      }}>
        {keys.map((key) => {
          const raw = indicators[key]
          const display = fmtIndicator(key, raw)
          const color = indicatorColor(key, raw)
          return (
            <div key={key} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '3px 0', borderBottom: '1px solid var(--color-border-row)' }}>
              <span style={{ ...LABEL, fontSize: 10 }}>{INDICATOR_LABELS[key]}</span>
              <span style={{ fontFamily: 'monospace', fontSize: 12, fontWeight: 600, color }}>{display}</span>
            </div>
          )
        })}
      </div>
    </div>
  )
}

// ── Flash banner hook (new trade or signal) ────────────────────────────────────

function useFlash(value: number) {
  const [flash, setFlash] = useState(false)
  const prevRef = useRef(value)
  useEffect(() => {
    if (value !== prevRef.current && value > prevRef.current) {
      prevRef.current = value
      queueMicrotask(() => setFlash(true))
      const t = setTimeout(() => setFlash(false), 800)
      return () => clearTimeout(t)
    }
    prevRef.current = value
  }, [value])
  return flash
}

// ── Bottom tab panel ───────────────────────────────────────────────────────────

function BottomTabs({ state }: { state: any }) {
  const [activeTab, setActiveTab] = useState('trades')

  const trades = state?.trade_history ?? state?.recent_trades ?? []
  const signals = state?.signal_log ?? []

  const tradeFlash = useFlash(trades.length)
  const signalFlash = useFlash(signals.length)

  const tabStyle = (active: boolean, flash: boolean) => ({
    padding: '7px 16px',
    fontFamily: 'monospace',
    fontSize: 11,
    fontWeight: active ? 700 : 400,
    color: active ? 'var(--color-fg)' : 'var(--color-text-muted)',
    background: active ? 'var(--color-border)' : 'transparent',
    border: 'none',
    borderRadius: '4px 4px 0 0',
    cursor: 'pointer',
    outline: 'none',
    transition: flash ? 'background 0.1s' : undefined,
    boxShadow: flash ? '0 0 0 2px #f59e0b44' : undefined,
  })

  return (
    <div style={{ ...CARD, padding: 0 }}>
      {/* Tab bar */}
      <div className="border-b border-border" style={{
        display: 'flex',
        padding: '0 12px',
        gap: 4,
        background: 'var(--color-bg)',
        borderRadius: '6px 6px 0 0',
      }}>
        <button style={tabStyle(activeTab === 'trades', tradeFlash)} onClick={() => setActiveTab('trades')}>
          TRADES ({trades.length})
        </button>
        <button style={tabStyle(activeTab === 'signals', signalFlash)} onClick={() => setActiveTab('signals')}>
          SIGNALS ({signals.length})
        </button>
      </div>

      {/* Tab content */}
      <div style={{ padding: '12px 14px' }}>
        {activeTab === 'trades' ? (
          <TradesDetailTable trades={trades} />
        ) : (
          <SignalLog signals={signals} />
        )}
      </div>
    </div>
  )
}

// ── Safety banners: reconciliation refusal + exit_wedged ────────────────────────

/**
 * ReconciliationAlert — surfaces a mainnet-arm refusal instead of letting it
 * silently vanish (JD-style honesty guard).
 *
 * CRITICAL (JD C1): the backend NEVER writes a nested `reconciliation.status`
 * for a refusal. The refusal diagnostic snapshot (scripts/run_live_nautilus.py
 * `_handle_mainnet_reconciliation`) writes `status`/`reason` at the TOP LEVEL
 * of the snapshot, replacing the whole file (there is no `node.run()`, so
 * there is no nested `reconciliation` field at all on that snapshot). The
 * normal-path `reconciliation` field (`{outcome, persisted_position,
 * portfolio}`) is a DIFFERENT, non-refusal shape used only for an informational
 * note on the happy path. Gating the critical alarm on the nested shape means
 * a real refusal never fires it — fixed here to read the top-level snapshot.
 */
function ReconciliationAlert({
  state,
  sessionId = null,
  token = null,
}: {
  state: any
  sessionId?: string | null
  token?: string | null
}) {
  // Hooks must always run (React rules of hooks) — guard the render below,
  // not this call.
  const { clearDiagnostic, isPending, lastResult, lastError, isUnauthorized } = useClearDiagnostic(sessionId, token)

  if (!state || state.status !== 'reconciliation_refused') return null
  const reason = state.reason ?? 'Reconciliation refused arming — see backend logs.'
  // NEW-6: surface how old this refusal diagnostic is — a 5-minute-old
  // refusal and a 5-day-old one demand very different operator reactions.
  const age = formatRelativeAge(state.heartbeat_ts)

  const clearedStatus = typeof lastResult?.status === 'string' ? lastResult.status : null
  const errorMessage = isUnauthorized ? UNAUTHORIZED_MESSAGE : lastError

  return (
    <div
      role="alert"
      style={{
        background: '#450a0a',
        border: '2px solid #7f1d1d',
        borderRadius: 6,
        padding: '10px 14px',
        marginBottom: 8,
        fontFamily: 'monospace',
      }}
    >
      <div style={{ color: '#f87171', fontSize: 12, fontWeight: 700, letterSpacing: '0.05em' }}>
        RECONCILIATION REFUSED — ARM ABORTED
      </div>
      <div style={{ color: '#fca5a5', fontSize: 11, marginTop: 4 }}>{reason}</div>
      <div style={{ color: '#fca5a5', fontSize: 10, marginTop: 2, opacity: 0.75 }}>
        refused {age}
      </div>
      {(state.persisted_position !== undefined || state.portfolio !== undefined) && (
        <div style={{ color: '#fca5a5', fontSize: 11, marginTop: 4, opacity: 0.85 }}>
          persisted_position: {state.persisted_position === null || state.persisted_position === undefined
            ? 'none'
            : JSON.stringify(state.persisted_position)}
          {' · '}
          portfolio: {state.portfolio ?? '—'}
        </div>
      )}
      <div style={{ marginTop: 8, display: 'flex', alignItems: 'center', gap: 10 }}>
        <button
          type="button"
          onClick={() => { void clearDiagnostic() }}
          disabled={isPending}
          style={{
            fontFamily: 'monospace',
            fontSize: 11,
            fontWeight: 700,
            padding: '5px 12px',
            borderRadius: 4,
            border: '1px solid #7f1d1d',
            letterSpacing: '0.05em',
            background: isPending ? 'var(--color-surface-2)' : '#7f1d1d',
            color: isPending ? 'var(--color-text-muted)' : '#fca5a5',
            cursor: isPending ? 'not-allowed' : 'pointer',
          }}
        >
          {isPending ? 'Clearing...' : 'Acknowledge & clear diagnostic'}
        </button>
        {errorMessage && (
          <span role="status" style={{ color: '#f43f5e', fontSize: 11 }}>
            {errorMessage}
          </span>
        )}
        {!errorMessage && clearedStatus && (
          <span role="status" style={{ color: '#4ade80', fontSize: 11 }}>
            {clearedStatus === 'cleared' ? 'Diagnostic cleared' : 'No diagnostic to clear'}
          </span>
        )}
      </div>
    </div>
  )
}

/**
 * ExitWedgedAlert — `status === 'exit_wedged'` means the backend deliberately
 * kept the node ALIVE (not offline) because an exit could not be confirmed —
 * the operator must be alarmed and act (e.g. Flatten All), not shown a bland
 * "waiting for data" placeholder.
 */
function ExitWedgedAlert() {
  return (
    <div
      role="alert"
      style={{
        background: '#450a0a',
        border: '2px solid #7f1d1d',
        borderRadius: 6,
        padding: '10px 14px',
        marginBottom: 8,
        fontFamily: 'monospace',
      }}
    >
      <div style={{ color: '#f87171', fontSize: 12, fontWeight: 700, letterSpacing: '0.05em' }}>
        EXIT WEDGED — position exit could not be confirmed
      </div>
      <div style={{ color: '#fca5a5', fontSize: 11, marginTop: 4 }}>
        The node stayed alive so you can act. Check the position and consider Flatten All.
      </div>
    </div>
  )
}

// ── NautilusLivePanel ──────────────────────────────────────────────────────────

/**
 * @param {Object}      props
 * @param {string|null} [props.sessionId=null]
 *   When null or "_legacy", uses the existing WebSocket hook (backward-compat).
 *   When set to a per-session ID (PR2b), polls the REST per-session endpoint instead.
 */
export default function NautilusLivePanel({ sessionId = null }: { sessionId?: string | null }) {
  // Both hooks are ALWAYS called (React rules of hooks). The active one is
  // selected below based on sessionId so the caller can control the data source.
  const liveHook = useNautilusLive()
  // Pass null to the session hook when not needed — it short-circuits and returns
  // { state: null, isConnected: false } without any fetch.
  const perSessionId = sessionId && sessionId !== '_legacy' ? sessionId : null
  const sessionHook = useNautilusSessionState(perSessionId)

  const { state, isConnected } = perSessionId ? sessionHook : liveHook
  // exit_wedged is ALIVE-but-alarmed, not offline/waiting — the backend
  // deliberately keeps a wedged node running so the operator can act.
  const isRunning = Boolean(isConnected && state && (state.status === 'running' || state.status === 'exit_wedged'))
  const isExitWedged = isConnected && state?.status === 'exit_wedged'
  const [cockpitMode, setCockpitMode] = useState<CockpitMode>('paper')
  const { token, setToken } = useLiveApiToken()

  // Mainnet/testnet danger chrome is driven by the RUNNING session's actual
  // mode (state.mode), never the operator's local ModeSelector dropdown.
  const runningMode = isRunning ? state?.mode : null
  const isMainnetRunning = runningMode === 'mainnet'
  const isTestnetRunning = runningMode === 'testnet'

  const panelStyle: Record<string, any> = { padding: '12px 16px', maxWidth: 1400, margin: '0 auto' }
  if (isMainnetRunning) {
    panelStyle.border = '2px solid #ef4444'
    panelStyle.borderRadius = 8
  } else if (isTestnetRunning) {
    panelStyle.border = '2px solid #f59e0b'
    panelStyle.borderRadius = 8
  }

  const flattenStatus = state
    ? {
        flatten_last_result: state.flatten_last_result,
        flatten_last_error: state.flatten_last_error,
        flatten_execution_failure_count: state.flatten_execution_failure_count,
        flatten_retry_count: state.flatten_retry_count,
        flatten_last_attempt_ts: state.flatten_last_attempt_ts,
      }
    : null

  return (
    <div style={panelStyle}>
      {isMainnetRunning && (
        <div
          role="alert"
          style={{
            background: '#450a0a',
            border: '2px solid #ef4444',
            borderRadius: 6,
            padding: '8px 14px',
            marginBottom: 8,
            color: '#f87171',
            fontFamily: 'monospace',
            fontSize: 12,
            fontWeight: 700,
            letterSpacing: '0.08em',
            textAlign: 'center',
          }}
        >
          LIVE MAINNET — REAL CAPITAL
        </div>
      )}
      <ReconciliationAlert state={state} sessionId={perSessionId} token={token} />
      {isExitWedged && <ExitWedgedAlert />}

      {/* TOP ZONE: token + ModeSelector + ControlBar + FlattenAll + StatusBar + RollingMetricsBar */}
      <LiveApiTokenInput token={token} onChange={setToken} />
      <ModeSelector onModeChange={setCockpitMode} disabled={isRunning} />
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
        <div style={{ flex: 1 }}>
          <ControlBar state={state} mode={cockpitMode} sessionId={perSessionId} token={token} />
        </div>
        <FlattenAllButton
          isSessionRunning={Boolean(isRunning)}
          sessionId={perSessionId}
          token={token}
          flattenStatus={flattenStatus}
        />
      </div>
      <StatusBar state={state} isConnected={isConnected} />

      {isRunning ? (
        <>
          <RollingMetricsBar
            metrics={state.rolling_metrics}
            tradeCount={(state.trade_history ?? state.recent_trades ?? []).length}
          />

          {/* MIDDLE ZONE: Price chart full width */}
          <div style={{ ...CARD, marginBottom: 8 }}>
            <div style={{ ...LABEL, marginBottom: 8 }}>PRICE (5m) — OHLC</div>
            <OHLCChart bars={state.ohlc_5m ?? []} indicators={state.indicators} />
          </div>

          {/* MIDDLE ZONE: Position + Equity side by side, then Indicators */}
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginBottom: 8 }}>
            <div>
              <PositionCard state={state} />
              <EquityCard state={state} />
            </div>
            <IndicatorsGrid state={state} />
          </div>

          {/* Status panels: ExecutionGate / Account / Risk limits (read-only) */}
          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 8, marginBottom: 8 }}>
            <ExecutionGatePanel sessionId={perSessionId} />
            <AccountStatusPanel sessionId={perSessionId} />
            {/* Risk caps must be labeled by the RUNNING session's actual mode
                (state.mode), NOT the operator's local ModeSelector dropdown
                (cockpitMode) — see JD FE4. Falls back to cockpitMode only
                when the running session hasn't reported a mode yet. */}
            <RiskLimitConfig mode={state?.mode ?? cockpitMode} sessionId={perSessionId} />
          </div>

          {/* BOTTOM ZONE: Tabs Trades / Signals */}
          <BottomTabs state={state} />
        </>
      ) : (
        <div className="text-fg-muted" style={{
          ...CARD,
          display: 'flex', alignItems: 'center', justifyContent: 'center',
          height: 200, fontFamily: 'monospace', fontSize: 13,
        }}>
          {isConnected ? 'Waiting for engine data...' : 'Connecting to backend...'}
        </div>
      )}
    </div>
  )
}
