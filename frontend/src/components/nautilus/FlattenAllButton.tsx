/**
 * FlattenAllButton — always-reachable panic button ("Flatten All" /
 * kill-switch) for the Nautilus live cockpit.
 *
 * Per ui-operator-contract: single click, no intermediate confirmation
 * dialog (safety action, not a trading action). Calls
 * POST /api/nautilus/live/flatten via useFlattenAll and shows an inline
 * acknowledgement banner once the request resolves.
 *
 * Props:
 *   isSessionRunning: boolean — gates visibility/enablement. When false, the
 *     button is disabled (nothing to flatten).
 */
import { useEffect, useState } from 'react'
import useFlattenAll from '../../hooks/useFlattenAll'

interface FlattenAllButtonProps {
  isSessionRunning: boolean
}

export default function FlattenAllButton({ isSessionRunning }: FlattenAllButtonProps) {
  const { flattenAll, isPending, lastResult, lastError } = useFlattenAll()
  const [ackVisible, setAckVisible] = useState(false)

  useEffect(() => {
    if (lastResult || lastError) {
      setAckVisible(true)
      const t = setTimeout(() => setAckVisible(false), 4000)
      return () => clearTimeout(t)
    }
  }, [lastResult, lastError])

  const disabled = !isSessionRunning || isPending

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
            color: lastError ? '#f43f5e' : '#4ade80',
          }}
        >
          {lastError ? `Flatten failed: ${lastError}` : 'Flatten signal sent'}
        </span>
      )}
    </div>
  )
}
