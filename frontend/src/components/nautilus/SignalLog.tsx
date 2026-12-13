/**
 * SignalLog — Reverse-chronological feed of the last 50 signals.
 *
 * Props:
 *   signals — array from snapshot.signal_log (newest last, reversed here)
 *
 * Each item shows: timestamp, strategy, direction, price.
 * Expand to see required_met and optional_met from evaluation.
 */
import { useState, useMemo } from 'react'
import { formatNumber } from '../../utils/format'

const MAX_DISPLAY = 50

const LABEL = { color: 'var(--color-text-muted)', fontSize: 10, fontFamily: 'monospace', letterSpacing: '0.06em' }

function fmtTs(ms) {
  if (!ms) return '—'
  return new Intl.DateTimeFormat('es-AR', {
    month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false,
  }).format(new Date(ms * (ms < 1e12 ? 1000 : 1)))
}

function signalColor(type) {
  if (!type) return '#94a3b8'
  const t = type.toUpperCase()
  if (t.includes('LONG')) return '#22c55e'
  if (t.includes('SHORT')) return '#f43f5e'
  if (t.includes('CLOSE')) return '#f59e0b'
  return '#94a3b8'
}

function ConditionBadge({ label, met }) {
  return (
    <span style={{
      display: 'inline-flex',
      alignItems: 'center',
      gap: 3,
      background: met ? '#22c55e18' : '#f43f5e18',
      border: `1px solid ${met ? '#22c55e44' : '#f43f5e44'}`,
      borderRadius: 4,
      padding: '1px 5px',
      fontSize: 10,
      fontFamily: 'monospace',
      color: met ? '#22c55e' : '#f43f5e',
      whiteSpace: 'nowrap',
    }}>
      {met ? '✓' : '✗'} {label}
    </span>
  )
}

function SignalItem({ sig }) {
  const [expanded, setExpanded] = useState(false)
  const sigType = sig.type || ''
  const color = signalColor(sigType)

  const hasEval = sig.evaluation && (
    Object.keys(sig.evaluation.required_met || {}).length > 0 ||
    Object.keys(sig.evaluation.optional_met || {}).length > 0
  )

  return (
    <div className="border-b border-border" style={{
      padding: '6px 0',
    }}>
      {/* Collapsed header row */}
      <div
        style={{ display: 'flex', alignItems: 'center', gap: 10, cursor: hasEval ? 'pointer' : 'default' }}
        onClick={hasEval ? () => setExpanded((e) => !e) : undefined}
      >
        {/* Timestamp */}
        <span style={{ ...LABEL, fontSize: 10, minWidth: 110 }}>
          {fmtTs(sig.ts)}
        </span>

        {/* Signal type badge */}
        <span style={{
          color,
          fontFamily: 'monospace',
          fontSize: 11,
          fontWeight: 700,
          background: `${color}18`,
          borderRadius: 4,
          padding: '1px 6px',
          minWidth: 70,
          textAlign: 'center',
        }}>
          {sigType}
        </span>

        {/* Strategy name */}
        <span className="text-fg-dim" style={{ fontFamily: 'monospace', fontSize: 10, flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
          {sig.strategy}
        </span>

        {/* Price */}
        <span className="text-fg" style={{ fontFamily: 'monospace', fontSize: 11, fontWeight: 600, minWidth: 80, textAlign: 'right' }}>
          ${formatNumber(sig.price, 2)}
        </span>

        {/* Conv score */}
        <span style={{ color: '#a78bfa', fontFamily: 'monospace', fontSize: 10, minWidth: 28, textAlign: 'right' }}>
          {sig.convergence_score > 0 ? `C${sig.convergence_score}` : ''}
        </span>

        {/* Expand chevron */}
        {hasEval && (
          <span className="text-fg-muted" style={{ fontSize: 10, marginLeft: 2 }}>
            {expanded ? '▲' : '▼'}
          </span>
        )}
      </div>

      {/* Expanded: required + optional conditions */}
      {expanded && sig.evaluation && (
        <div style={{ marginTop: 6, paddingLeft: 4 }}>
          {Object.keys(sig.evaluation.required_met || {}).length > 0 && (
            <div style={{ marginBottom: 4 }}>
              <span style={{ ...LABEL, fontSize: 9, marginRight: 6 }}>REQUIRED:</span>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 3 }}>
                {Object.entries(sig.evaluation.required_met).map(([k, v]) => (
                  <ConditionBadge key={k} label={k} met={v} />
                ))}
              </div>
            </div>
          )}
          {Object.keys(sig.evaluation.optional_met || {}).length > 0 && (
            <div>
              <span style={{ ...LABEL, fontSize: 9, marginRight: 6 }}>
                OPTIONAL ({sig.evaluation.optional_passed}/{Object.keys(sig.evaluation.optional_met).length}):
              </span>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 3 }}>
                {Object.entries(sig.evaluation.optional_met).map(([k, v]) => (
                  <ConditionBadge key={k} label={k} met={v} />
                ))}
              </div>
            </div>
          )}
          {sig.evaluation.reason && (
            <div style={{ ...LABEL, fontSize: 9, marginTop: 4, color: 'var(--color-fg-muted)' }}>
              reason: {sig.evaluation.reason}
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export default function SignalLog({ signals = [] }) {
  const displayed = useMemo(() => {
    // Reverse to show newest first, limit to MAX_DISPLAY
    return [...signals].reverse().slice(0, MAX_DISPLAY)
  }, [signals])

  if (displayed.length === 0) {
    return (
      <div className="text-fg-muted" style={{ padding: '24px 0', textAlign: 'center', fontFamily: 'monospace', fontSize: 12 }}>
        No signals yet — waiting for engine to trigger
      </div>
    )
  }

  return (
    <div style={{ maxHeight: 440, overflowY: 'auto' }}>
      <div style={{ padding: '0 2px' }}>
        {displayed.map((sig, i) => (
          <SignalItem key={`${sig.ts}-${i}`} sig={sig} />
        ))}
        {signals.length > MAX_DISPLAY && (
          <div className="text-fg-muted" style={{ padding: '8px 0', textAlign: 'center', fontFamily: 'monospace', fontSize: 10 }}>
            Showing last {MAX_DISPLAY} of {signals.length} signals
          </div>
        )}
      </div>
    </div>
  )
}
