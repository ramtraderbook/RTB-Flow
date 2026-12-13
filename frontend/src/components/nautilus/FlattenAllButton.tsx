/**
 * FlattenAllButton — always-reachable panic button ("Flatten All" /
 * kill-switch) for the Nautilus live cockpit.
 *
 * Per ui-operator-contract: single click, no intermediate confirmation
 * dialog (safety action, not a trading action). Calls
 * POST /api/nautilus/live/flatten via useFlattenAll and shows an inline
 * acknowledgement banner once the request resolves.
 *
 * Honesty guard (JD FE2 / paso8 T3): a 2xx response is NOT the same thing as
 * "the flatten actually happened". The backend can return 200 with a body
 * like `{"status":"not_running"}` — or an empty/HTML/malformed body that
 * fails JSON parsing and becomes `{}` — when there is no live session to
 * flatten or the endpoint didn't behave as expected. Neither must ever
 * render as a green success. This uses a POSITIVE ALLOW-LIST, not a
 * deny-list: only a payload whose `status` is EXACTLY the backend's real
 * success value counts as success (`"flatten_requested"` — the literal
 * string returned by `POST /api/nautilus/live/flatten` on
 * `backend_nautilus/api/live_routes.py`). A deny-list is unsafe here because
 * an empty/HTML/malformed 2xx body (parsed to `{}`) contains no denied
 * sentinel and would silently pass as success.
 *
 * Honesty guard (paso8-real-cockpit-ui #2): a 2xx POST response is also NOT
 * the same thing as "the flatten actually executed cleanly". The session
 * snapshot carries the REAL outcome (`flatten_last_result`,
 * `flatten_last_error`, `flatten_execution_failure_count`,
 * `flatten_retry_count`, `flatten_last_attempt_ts`). When the snapshot says
 * execution failed/is retrying, this button renders a DANGER state — "may
 * still be open" — even if the POST itself returned 2xx. The snapshot state
 * OVERRIDES the immediate POST-response feedback whenever it indicates
 * failure; it never downgrades a genuine POST failure to something calmer.
 *
 * Props:
 *   isSessionRunning: boolean — gates visibility/enablement. When false, the
 *     button is disabled (nothing to flatten).
 *   sessionId?: string | null — threads the active session into the flatten
 *     POST so it targets the right session (see useFlattenAll).
 *   token?: string | null — optional RTB_LIVE_API_TOKEN value; sent as
 *     X-RTB-Live-Token on the flatten POST. Empty/absent → no auth header.
 *   flattenStatus?: object | null — the snapshot's flatten_* fields (see
 *     above). Read-only; this component never re-derives them.
 */
import { useEffect, useState } from 'react'
import useFlattenAll from '../../hooks/useFlattenAll'

export interface FlattenStatusFields {
  flatten_last_result?: any
  flatten_last_error?: string | null
  flatten_execution_failure_count?: number | null
  flatten_retry_count?: number | null
  flatten_last_attempt_ts?: number | null
}

interface FlattenAllButtonProps {
  isSessionRunning: boolean
  sessionId?: string | null
  token?: string | null
  flattenStatus?: FlattenStatusFields | null
}

// POSITIVE ALLOW-LIST (T3): the ONLY `status` value that means the backend
// actually accepted/scheduled the flatten. Exact match against the literal
// string returned by POST /api/nautilus/live/flatten
// (backend_nautilus/api/live_routes.py `flatten_all_session`:
// `result = {"status": "flatten_requested"}`). Everything else — including an
// empty/HTML/malformed 2xx body that fails JSON parsing (parsed to `{}` by
// useFlattenAll) — must render as a non-success/danger state.
const SUCCESS_STATUS = 'flatten_requested'

// Snapshot-level result values that mean the flatten EXECUTION itself failed
// (not just "no session to flatten") — always danger, never green.
const EXECUTION_FAILURE_VALUES = new Set(['error', 'failed', 'schedule_failed', 'exchange_rejected'])

function isFlattenSuccess(result: any): boolean {
  if (!result) return false
  return typeof result.status === 'string' && result.status === SUCCESS_STATUS
}

function flattenWarningMessage(result: any): string {
  if (result?.status === 'not_running') return 'No live session to flatten'
  if (result?.status === 'unavailable') return 'Flatten status unavailable'
  return 'Flatten was not accepted'
}

function resultValue(result: any): string | null {
  if (typeof result === 'string') return result
  if (result && typeof result.status === 'string') return result.status
  return null
}

function isExecutionFailure(flattenStatus?: FlattenStatusFields | null): boolean {
  if (!flattenStatus) return false
  if ((flattenStatus.flatten_execution_failure_count ?? 0) > 0) return true
  if (flattenStatus.flatten_last_error) return true
  const resultVal = resultValue(flattenStatus.flatten_last_result)
  if (resultVal && EXECUTION_FAILURE_VALUES.has(resultVal)) return true
  return false
}

export default function FlattenAllButton({
  isSessionRunning,
  sessionId = null,
  token = null,
  flattenStatus = null,
}: FlattenAllButtonProps) {
  const { flattenAll, isPending, lastResult, lastError, isUnauthorized } = useFlattenAll(sessionId, token)
  const [ackVisible, setAckVisible] = useState(false)

  useEffect(() => {
    if (lastResult || lastError) {
      queueMicrotask(() => setAckVisible(true))
      const t = setTimeout(() => setAckVisible(false), 4000)
      return () => clearTimeout(t)
    }
  }, [lastResult, lastError])

  const disabled = !isSessionRunning || isPending
  const executionFailure = isExecutionFailure(flattenStatus)
  // Snapshot execution-failure state OVERRIDES a green POST-response ack —
  // it never softens a genuine POST-level failure.
  const success = !lastError && !executionFailure && isFlattenSuccess(lastResult)

  const ackMessage = isUnauthorized
    ? 'Flatten failed: unauthorized — set the live API token'
    : executionFailure
      ? 'Flatten FAILED / retrying — position may still be open'
      : lastError
        ? `Flatten failed: ${lastError}`
        : success
          ? 'Flatten signal sent'
          : `Flatten failed: ${flattenWarningMessage(lastResult)}`

  // The persistent execution-failure alert stays visible independent of the
  // transient 4s post-click ack — the operator must not lose this signal.
  const showAlert = ackVisible || executionFailure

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
          background: disabled ? 'var(--color-surface-2)' : '#7f1d1d',
          color: disabled ? 'var(--color-text-muted)' : '#fca5a5',
          cursor: disabled ? 'not-allowed' : 'pointer',
        }}
      >
        {isPending ? 'FLATTENING...' : 'FLATTEN ALL'}
      </button>

      {showAlert && (
        <span
          role="status"
          style={{
            fontFamily: 'monospace',
            fontSize: 11,
            fontWeight: executionFailure ? 700 : 400,
            color: success ? '#4ade80' : '#f43f5e',
          }}
        >
          {ackMessage}
        </span>
      )}
    </div>
  )
}
