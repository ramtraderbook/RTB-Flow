/**
 * ModeSelector — segmented paper/testnet/real mode control for the Nautilus
 * live cockpit (per specs/ui-operator-contract).
 *
 * Responsibilities:
 * - Lets the operator pick paper/testnet/real. paper/testnet are the neutral,
 *   immediate-availability path (no extra confirmation).
 * - Selecting `real` reveals a typed-CONFIRM guard (must type the literal
 *   string "CONFIRM", case-sensitive) before the launch action becomes
 *   available, and applies danger (red) styling for as long as `real` stays
 *   selected.
 * - This component NEVER issues an HTTP request itself. For paper/testnet it
 *   only reports the selected mode via `onModeChange` (the caller — e.g.
 *   ControlBar — decides whether/how to include `mode` in its own
 *   POST /api/nautilus/live/start body). For `real`, clicking the (now
 *   enabled) launch action never calls any callback that could reach a
 *   fetch — it only reveals CLI-only launch instructions, since the backend
 *   hard-refuses `mode=real` over HTTP (see paper-session-control spec).
 *
 * Props:
 *   onModeChange?: (mode: 'paper' | 'testnet' | 'real') => void
 *   onLaunch?: (mode: 'paper' | 'testnet') => void — called ONLY for
 *     paper/testnet when the launch action is clicked. Never called for real.
 *   disabled?: boolean — external disable (e.g. a session is already running);
 *     applies to the paper/testnet launch action only, mirroring existing
 *     session-state rules. `real`'s launch action has its own CONFIRM gate on
 *     top of this.
 */
import { useState, useEffect } from 'react'

export type CockpitMode = 'paper' | 'testnet' | 'real'

interface ModeSelectorProps {
  onModeChange?: (mode: CockpitMode) => void
  onLaunch?: (mode: 'paper' | 'testnet') => void
  disabled?: boolean
}

const CARD = {
  background: 'var(--color-panel-alt)',
  borderRadius: 6,
  padding: '10px 14px',
}

const DANGER_CARD = {
  background: '#450a0a',
  border: '1px solid #7f1d1d',
  borderRadius: 6,
  padding: '10px 14px',
}

const SEGMENT_BASE = {
  fontFamily: 'monospace',
  fontSize: 12,
  fontWeight: 600,
  padding: '6px 14px',
  borderRadius: 4,
  border: '1px solid #334155',
  cursor: 'pointer',
  letterSpacing: '0.05em',
}

const CLI_COMMAND = 'run_live_nautilus.py --real --confirm-mainnet <MAINNET_CONFIRM_TOKEN>'
const CLI_ENV_VARS = [
  'MAINNET_EXEC_ENABLED',
  'MAINNET_EXEC_DRY_RUN',
  'MAINNET_CONFIRM_TOKEN',
  'BINANCE_API_KEY',
  'BINANCE_API_SECRET',
]

export default function ModeSelector({ onModeChange, onLaunch, disabled = false }: ModeSelectorProps) {
  const [mode, setMode] = useState<CockpitMode>('paper')
  const [confirmText, setConfirmText] = useState('')
  const [showCliInstructions, setShowCliInstructions] = useState(false)

  const isReal = mode === 'real'
  const confirmMatches = confirmText === 'CONFIRM'

  useEffect(() => {
    onModeChange?.(mode)
  }, [mode, onModeChange])

  function selectMode(next: CockpitMode) {
    setMode(next)
    if (next !== 'real') {
      setConfirmText('')
      setShowCliInstructions(false)
    }
  }

  function handleLaunchClick() {
    if (mode === 'real') {
      if (!confirmMatches) return
      // Real mode NEVER reaches a fetch call — only reveals CLI guidance.
      setShowCliInstructions(true)
      return
    }
    onLaunch?.(mode)
  }

  const launchDisabled = isReal ? !confirmMatches : disabled

  const segmentStyle = (value: CockpitMode) => ({
    ...SEGMENT_BASE,
    background: mode === value ? (value === 'real' ? '#7f1d1d' : 'var(--color-surface-2)') : 'transparent',
    color: mode === value ? (value === 'real' ? '#f87171' : '#e2e8f0') : 'var(--color-text-muted)',
    borderColor: mode === value && value === 'real' ? '#f87171' : '#334155',
  })

  return (
    <div
      role="group"
      aria-label="Execution mode selector"
      style={{ ...(isReal ? DANGER_CARD : CARD), display: 'flex', flexDirection: 'column', gap: 8, marginBottom: 8 }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
        <span style={{ color: 'var(--color-text-muted)', fontFamily: 'monospace', fontSize: 11, letterSpacing: '0.06em' }}>
          MODE
        </span>
        <button type="button" style={segmentStyle('paper')} onClick={() => selectMode('paper')}>
          PAPER
        </button>
        <button type="button" style={segmentStyle('testnet')} onClick={() => selectMode('testnet')}>
          TESTNET
        </button>
        <button type="button" style={segmentStyle('real')} onClick={() => selectMode('real')}>
          REAL
        </button>

        <button
          type="button"
          onClick={handleLaunchClick}
          disabled={launchDisabled}
          style={{
            fontFamily: 'monospace',
            fontSize: 12,
            fontWeight: 600,
            padding: '6px 14px',
            borderRadius: 4,
            border: 'none',
            marginLeft: 'auto',
            letterSpacing: '0.05em',
            background: launchDisabled ? 'var(--color-surface-2)' : (isReal ? '#7f1d1d' : '#14532d'),
            color: launchDisabled ? 'var(--color-text-muted)' : (isReal ? '#f87171' : '#4ade80'),
            cursor: launchDisabled ? 'not-allowed' : 'pointer',
          }}
        >
          {isReal ? 'Show CLI Launch Instructions' : 'Launch'}
        </button>
      </div>

      {isReal && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
          <div style={{ color: '#f87171', fontFamily: 'monospace', fontSize: 11, fontWeight: 700 }}>
            REAL (MAINNET) — real capital. HTTP cannot arm mainnet.
          </div>
          <label style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ color: '#fca5a5', fontFamily: 'monospace', fontSize: 11 }}>
              Type CONFIRM to continue:
            </span>
            <input
              type="text"
              value={confirmText}
              onChange={(e) => setConfirmText(e.target.value)}
              aria-label="CONFIRM"
              placeholder="CONFIRM"
              style={{
                background: '#1a0a0a',
                border: '1px solid #7f1d1d',
                borderRadius: 4,
                fontFamily: 'monospace',
                fontSize: 12,
                padding: '5px 8px',
                color: '#f87171',
                outline: 'none',
              }}
            />
          </label>

          {showCliInstructions && (
            <div
              data-testid="mainnet-cli-instructions"
              style={{
                background: '#1a0a0a',
                border: '1px dashed #7f1d1d',
                borderRadius: 4,
                padding: '8px 10px',
                color: '#fca5a5',
                fontFamily: 'monospace',
                fontSize: 11,
                lineHeight: 1.6,
              }}
            >
              <div>Mainnet arming is CLI-only. Run this on the host, after the 5-gate
                chain evidence is in place (see docs/STRATEGY_PROMOTION_WORKFLOW.md):</div>
              <div style={{ marginTop: 4 }}>
                <code>python scripts/{CLI_COMMAND}</code>
              </div>
              <div style={{ marginTop: 4 }}>Required env vars (values never entered here):</div>
              <ul style={{ margin: '4px 0 0 16px', padding: 0 }}>
                {CLI_ENV_VARS.map((v) => <li key={v}><code>{v}</code></li>)}
              </ul>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
