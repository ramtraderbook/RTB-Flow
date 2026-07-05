/**
 * FlattenAllButton — always-reachable panic button ("Flatten All" /
 * kill-switch) for the Nautilus live cockpit.
 *
 * Per ui-operator-contract: single click, no intermediate confirmation
 * dialog (safety action, not a trading action). Calls
 * POST /api/nautilus/live/flatten via useFlattenAll and shows an inline
 * acknowledgement banner once the request resolves.
 *
 * Honesty guard (JD FE2): a 2xx response is NOT the same thing as "the
 * flatten actually happened". The backend can return 200 with a body like
 * `{"status":"not_running"}` when there is no live session to flatten — that
 * must NEVER render as a green success. Only a payload whose `status` is a
 * real acceptance/scheduling value (i.e. present and not one of the known
 * non-success sentinels) counts as success; everything else — network
 * rejection, non-2xx, or a non-success status sentinel — renders the danger
 * (warning/error) state.
 *
 * Props:
 *   isSessionRunning: boolean — gates visibility/enablement. When false, the
 *     button is disabled (nothing to flatten).
 *   sessionId?: string | null — threads the active session into the flatten
 *     POST so it targets the right session (see useFlattenAll).
 */
import { useEffect, useState } from 'react'
import useFlattenAll from '../../hooks/useFlattenAll'

interface FlattenAllButtonProps {
  isSessionRunning: boolean
  sessionId?: string | null
}

// Status sentinels the backend can return with a 2xx body that do NOT mean
// "flatten accepted/scheduled" — never treat these as success.
const NON_SUCCESS_STATUSES = new Set(['not_running', 'unavailable'])

function isFlattenSuccess(result: any): boolean {
  if (!result) return false
  if (typeof result.status === 'string' && NON_SUCCESS_STATUSES.has(result.status)) {
    return false
  }
  return true
}

function flattenWarningMessage(result: any): string {
  if (result?.status === 'not_running') return 'No live session to flatten'
  if (result?.status === 'unavailable') return 'Flatten status unavailable'
  return 'Flatten was not accepted'
}

export default function FlattenAllButton({ isSessionRunning, sessionId = null }: FlattenAllButtonProps) {
  const { flattenAll, isPending, lastResult, lastError } = useFlattenAll(sessionId)
  const [ackVisible, setAckVisible] = useState(false)

  useEffect(() => {
    if (lastResult || lastError) {
      setAckVisible(true)
      const t = setTimeout(() => setAckVisible(false), 4000)
      return () => clearTimeout(t)
    }
  }, [lastResult, lastError])

  const disabled = !isSessionRunning || isPending
  const success = !lastError && isFlattenSuccess(lastResult)
  const ackMessage = lastError
    ? `Flatten failed: ${lastError}`
    : success
      ? 'Flatten signal sent'
      : `Flatten failed: ${flattenWarningMessage(lastResult)}`

  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
      <button
        type="button"
        onClick={() => { void flattenAll() }}
        disabled={disabled}
        aria-label="Flatten All"
        style={{
          fontFamily: 'monospace',
          fontSize: 12,
          fontWeight: 700,
          padding: '6px 16px',
          borderRadius: 4,
          border: '1px solid #7f1d1d',
          letterSpacing: '0.08em',
          background: disabled ? '#1e293b' : '#7f1d1d',
          color: disabled ? '#475569' : '#fca5a5',
          cursor: disabled ? 'not-allowed' : 'pointer',
        }}
      >
        {isPending ? 'FLATTENING...' : 'FLATTEN ALL'}
      </button>

      {ackVisible && (
        <span
          role="status"
          style={{
            fontFamily: 'monospace',
            fontSize: 11,
            color: success ? '#4ade80' : '#f43f5e',
          }}
        >
          {ackMessage}
        </span>
      )}
    </div>
  )
}
