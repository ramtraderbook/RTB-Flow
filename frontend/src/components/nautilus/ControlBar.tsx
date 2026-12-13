/**
 * ControlBar — Paper session lifecycle controls for NautilusLivePanel.
 *
 * Fetches strategy list from GET /api/nautilus/live/strategies on mount.
 * Start/Stop buttons react to the WS snapshot status (state prop from useNautilusLive).
 *
 * Disabled logic:
 *   offline  → Start enabled, Stop disabled
 *   running  → Start disabled, Stop enabled
 *   stopping → both disabled, Stop label shows "Deteniendo..."
 *
 * "stopping" is a local flag set on Stop click; reset when WS reports offline.
 *
 * Per-session STOP + auth token (paso8-real-cockpit-ui #4/#5): when `sessionId`
 * is provided, Stop targets that session (`?session_id=`) instead of the
 * legacy singleton. Start deliberately stays singleton-only (paper/testnet
 * launches always create/replace the legacy session). Both Start and Stop
 * send `token` as header `X-RTB-Live-Token` when non-empty (opt-in
 * RTB_LIVE_API_TOKEN gate) — a 401 response surfaces a clear "unauthorized"
 * inline message rather than a silent failure.
 */
import { useState, useEffect } from 'react'
import type { CockpitMode } from './ModeSelector'
import { buildLiveAuthHeaders, UNAUTHORIZED_MESSAGE } from '../../hooks/useLiveApiToken'

interface ControlBarProps {
  state: any
  mode?: CockpitMode
  sessionId?: string | null
  token?: string | null
}

const CARD = {
  background: 'var(--color-panel-alt)',
  borderRadius: 6,
  padding: '10px 14px',
}

const INPUT = {
  background: 'var(--color-bg)',
  border: '1px solid var(--color-border-strong)',
  borderRadius: 4,
  fontFamily: 'monospace',
  fontSize: 12,
  padding: '5px 8px',
  outline: 'none',
}

const BTN_BASE = {
  fontFamily: 'monospace',
  fontSize: 12,
  fontWeight: 600,
  padding: '6px 14px',
  borderRadius: 4,
  border: 'none',
  letterSpacing: '0.05em',
}

export default function ControlBar({ state, mode, sessionId = null, token = null }: ControlBarProps) {
  const [strategyList, setStrategyList] = useState<string[]>([])
  const [selectedStrategy, setSelectedStrategy] = useState('')
  const [capital, setCapital] = useState('')
  const [stopping, setStopping] = useState(false)
  const [error, setError] = useState<string | null>(null)

  // Fetch available strategies once on mount
  useEffect(() => {
    fetch('/api/nautilus/live/strategies')
      .then(r => r.json())
      .then(data => {
        const list = data.strategies ?? []
        setStrategyList(list)
        if (list.length > 0) setSelectedStrategy(list[0])
      })
      .catch(() => {})
  }, [])

  // exit_wedged is ALIVE-but-alarmed (the backend deliberately keeps the node
  // running so the operator can act), NOT a stopped/offline state — Stop must
  // stay enabled and Start must stay disabled during a wedge (W1, mirrors
  // NautilusLivePanel's isRunning derivation).
  const isRunning = state?.status === 'running' || state?.status === 'exit_wedged'

  // Reset local "stopping" state when WS reports the session is no longer alive
  useEffect(() => {
    if (stopping && !isRunning) {
      queueMicrotask(() => setStopping(false))
    }
  }, [state, stopping, isRunning])

  // JD round-2 NEW-3: `reconciliation_refused` is a deliberate mainnet
  // arm-refusal diagnostic snapshot — it is the ONLY record of WHY mainnet
  // refused to arm. Launching a new (paper) session overwrites the legacy
  // singleton snapshot file and destroys that diagnostic before the operator
  // has a chance to read it. Disable Start while this diagnostic is showing;
  // normal offline/stopped states are unaffected.
  const isReconciliationRefused = state?.status === 'reconciliation_refused'

  // SAFETY BOUNDARY: mode === 'real' NEVER reaches this Start button either —
  // the backend hard-refuses mode=real over HTTP (paper-session-control), and
  // this UI never even attempts it. Real launch is CLI-only (ModeSelector
  // surfaces the CLI instructions instead).
  const startDisabled = stopping || isRunning || !selectedStrategy || mode === 'real' || isReconciliationRefused
  const stopDisabled  = stopping || !isRunning

  async function handleStart() {
    setError(null)
    if (mode === 'real') return
    const body: { strategy: string; capital?: number; mode?: 'testnet' } = { strategy: selectedStrategy }
    const parsed = parseFloat(capital)
    if (!isNaN(parsed) && parsed > 0) body.capital = parsed
    if (mode === 'testnet') body.mode = 'testnet'
    try {
      const res = await fetch('/api/nautilus/live/start', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', ...buildLiveAuthHeaders(token) },
        body: JSON.stringify(body),
      })
      if (!res.ok) {
        if (res.status === 401) {
          setError(UNAUTHORIZED_MESSAGE)
        } else {
          const data = await res.json().catch(() => ({}))
          setError(data.detail ?? `Error ${res.status}`)
        }
      }
    } catch {
      setError('Error de conexión')
    }
  }

  async function handleStop() {
    setError(null)
    setStopping(true)
    try {
      const url = sessionId
        ? `/api/nautilus/live/stop?session_id=${encodeURIComponent(sessionId)}`
        : '/api/nautilus/live/stop'
      const res = await fetch(url, {
        method: 'POST',
        headers: buildLiveAuthHeaders(token),
      })
      // W2: ANY non-2xx response (401, 400 invalid session_id — newly
      // reachable via the ?session_id= path, 500, etc.) must surface an
      // error AND reset `stopping` — otherwise the button wedges on
      // "Deteniendo..." forever while the session never actually stopped.
      if (res && !res.ok) {
        if (res.status === 401) {
          setError(UNAUTHORIZED_MESSAGE)
        } else {
          const data = await res.json().catch(() => ({}))
          setError(data.detail ?? `Error ${res.status}`)
        }
        setStopping(false)
      }
    } catch {
      setError('Error de conexión')
      setStopping(false)
    }
  }

  return (
    <div className="border border-border" style={{ ...CARD, display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8, flexWrap: 'wrap' }}>
      {/* Strategy selector */}
      <select
        value={selectedStrategy}
        onChange={e => setSelectedStrategy(e.target.value)}
        disabled={isRunning || stopping}
        className="text-fg"
        style={{ ...INPUT, minWidth: 210, opacity: (isRunning || stopping) ? 0.5 : 1, cursor: (isRunning || stopping) ? 'not-allowed' : 'pointer' }}
      >
        <option value="">— Seleccionar estrategia —</option>
        {strategyList.map(s => <option key={s} value={s}>{s}</option>)}
      </select>

      {/* Capital input */}
      <input
        type="number"
        placeholder="Capital (USDT)"
        value={capital}
        onChange={e => setCapital(e.target.value)}
        disabled={isRunning || stopping}
        min={0}
        step={100}
        className="text-fg"
        style={{ ...INPUT, width: 140, opacity: (isRunning || stopping) ? 0.5 : 1 }}
        aria-label="Capital"
      />

      {/* Start */}
      <button
        onClick={handleStart}
        disabled={startDisabled}
        title={isReconciliationRefused ? 'Clear the refusal diagnostic first — starting a new session will erase the arm-refusal record' : undefined}
        style={{
          ...BTN_BASE,
          background: startDisabled ? 'var(--color-surface-2)' : '#14532d',
          color: startDisabled ? 'var(--color-text-muted)' : '#4ade80',
          cursor: startDisabled ? 'not-allowed' : 'pointer',
        }}
      >
        Iniciar
      </button>

      {/* Stop */}
      <button
        onClick={handleStop}
        disabled={stopDisabled}
        style={{
          ...BTN_BASE,
          background: stopDisabled ? 'var(--color-surface-2)' : '#7f1d1d',
          color: stopDisabled ? 'var(--color-text-muted)' : '#f87171',
          cursor: stopDisabled ? 'not-allowed' : 'pointer',
        }}
      >
        {stopping ? 'Deteniendo...' : 'Detener'}
      </button>

      {/* Inline error */}
      {error && (
        <span style={{ color: '#f43f5e', fontFamily: 'monospace', fontSize: 11 }}>
          {error}
        </span>
      )}
    </div>
  )
}
