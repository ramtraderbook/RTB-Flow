/**
 * SessionSelector — lists running/offline/halted sessions for operator selection.
 *
 * Rendered by NautilusLivePage when more than one session is discoverable. Clicking
 * a session row fires onSelect(session_id). The selected row is highlighted.
 *
 * Status colours follow the project semantic palette (FRONTEND_STYLE_GUIDE.md):
 *   running → #22c55e (green)
 *   refused → #ef4444 (danger red — mainnet reconciliation_refused diagnostic)
 *   halted  → #f59e0b (amber warning)
 *   offline → #94a3b8 (neutral grey)
 *
 * Numeric format: European convention (period thousands, comma decimal) via
 * Intl.NumberFormat.
 */
import { useMemo } from 'react'
import SessionSafetySummary from './SessionSafetySummary'

// ── Shared styles (matches NautilusLivePanel CARD / LABEL / VALUE) ────────────

const CARD = {
  background: 'var(--color-panel-alt)',
  borderRadius: 6,
  padding: '12px 14px',
  marginBottom: 8,
}

const LABEL = {
  color: 'var(--color-text-muted)',
  fontSize: 11,
  fontFamily: 'monospace',
  letterSpacing: '0.06em',
}

// ── Status badge ──────────────────────────────────────────────────────────────

const STATUS_CFG = {
  running: { color: '#22c55e', glow: '0 0 5px #22c55e', label: 'RUNNING' },
  // S6: process died / heartbeat stopped with a position or live orders in its
  // last snapshot — distinct from a clean stop (offline).
  dead_with_position: { color: '#ef4444', glow: '0 0 6px #ef4444', label: 'POSICIÓN ABIERTA' },
  unconfirmed_flat: { color: '#ef4444', glow: '0 0 6px #ef4444', label: 'SIN CONFIRMAR PLANO' },
  // NEW-4: a session whose reconciliation refused to arm must stand out
  // distinctly (danger red) from a merely halted/offline session — an
  // operator scanning the picker needs to spot it immediately.
  refused: { color: '#ef4444', glow: '0 0 6px #ef4444', label: 'REFUSED' },
  halted: { color: '#f59e0b', glow: '0 0 5px #f59e0b', label: 'HALTED' },
  offline: { color: '#94a3b8', glow: 'none', label: 'OFFLINE' },
}

function StatusDot({ status }) {
  const cfg = STATUS_CFG[status] ?? STATUS_CFG.offline
  return (
    <span
      style={{
        display: 'inline-block',
        width: 8,
        height: 8,
        borderRadius: '50%',
        background: cfg.color,
        boxShadow: cfg.glow,
        flexShrink: 0,
      }}
    />
  )
}

function StatusBadge({ status }) {
  const cfg = STATUS_CFG[status] ?? STATUS_CFG.offline
  return (
    <span
      style={{
        color: cfg.color,
        fontFamily: 'monospace',
        fontSize: 10,
        fontWeight: 700,
        letterSpacing: '0.08em',
      }}
    >
      {cfg.label}
    </span>
  )
}

// ── Numeric helpers ───────────────────────────────────────────────────────────

const _numFmt = new Intl.NumberFormat('es-AR', {
  minimumFractionDigits: 2,
  maximumFractionDigits: 2,
})

function fmtCapital(val) {
  if (val === null || val === undefined) return '—'
  return `$${_numFmt.format(val)}`
}

function fmtPnl(val) {
  if (val === null || val === undefined) return '—'
  const sign = val >= 0 ? '+' : ''
  const color = val >= 0 ? '#22c55e' : '#f43f5e'
  return <span style={{ color }}>{sign}{_numFmt.format(val)}%</span>
}

// ── Session row ───────────────────────────────────────────────────────────────

function SessionRow({ session, selected, onSelect }) {
  const isSelected = selected === session.session_id
  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => onSelect(session.session_id)}
      onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') onSelect(session.session_id) }}
      style={{
        display: 'flex',
        flexDirection: 'column',
        gap: 4,
        padding: '8px 10px',
        borderRadius: 4,
        cursor: 'pointer',
        background: isSelected ? 'var(--color-panel)' : 'transparent',
        border: isSelected ? '1px solid var(--color-border-strong)' : '1px solid transparent',
        outline: 'none',
        transition: 'background 0.15s',
        userSelect: 'none',
      }}
    >
      <div style={{ display: 'flex', alignItems: 'center', gap: 12 }}>
        <StatusDot status={session.status} />

        {/* Strategy name */}
        <span
          style={{
            fontFamily: 'monospace',
            fontSize: 12,
            color: isSelected ? 'var(--color-fg)' : 'var(--color-fg-dim)',
            fontWeight: isSelected ? 700 : 400,
            flex: '1 1 auto',
            overflow: 'hidden',
            textOverflow: 'ellipsis',
            whiteSpace: 'nowrap',
          }}
        >
          {session.strategy}
        </span>

        {/* Status badge */}
        <StatusBadge status={session.status} />

        {/* Capital */}
        <span
          className="text-fg-dim"
          style={{
            fontFamily: 'monospace',
            fontSize: 11,
            minWidth: 80,
            textAlign: 'right',
          }}
        >
          {fmtCapital(session.capital)}
        </span>

        {/* PnL % */}
        <span
          style={{
            fontFamily: 'monospace',
            fontSize: 11,
            minWidth: 56,
            textAlign: 'right',
          }}
        >
          {fmtPnl(session.pnl_pct)}
        </span>
      </div>

      <SessionSafetySummary fields={session} />
    </div>
  )
}

// ── SessionSelector ───────────────────────────────────────────────────────────

/**
 * @param {Object}   props
 * @param {Array}    props.sessions      — list of session summary objects
 * @param {string}   props.selectedId    — currently selected session_id
 * @param {Function} props.onSelect      — (session_id: string) => void
 * @param {boolean}  props.isLoading     — true while first fetch is pending
 */
export default function SessionSelector({ sessions, selectedId, onSelect, isLoading }) {
  // Put running sessions first, then refused (a real arm-refusal diagnostic
  // is an alarm state — grouped right below running/near the top so an
  // operator scanning the picker sees it immediately), then halted, then offline.
  const sorted = useMemo(() => {
    const order = { running: 0, dead_with_position: 1, unconfirmed_flat: 2, refused: 3, halted: 4, offline: 5 }
    return [...sessions].sort((a, b) => {
      const oa = order[a.status] ?? 5
      const ob = order[b.status] ?? 5
      if (oa !== ob) return oa - ob
      return (a.strategy ?? '').localeCompare(b.strategy ?? '')
    })
  }, [sessions])

  if (isLoading) {
    return (
      <div className="border border-border text-fg-muted" style={{ ...CARD, fontFamily: 'monospace', fontSize: 12 }}>
        Scanning sessions...
      </div>
    )
  }

  if (sorted.length === 0) {
    return (
      <div className="border border-border text-fg-muted" style={{ ...CARD, fontFamily: 'monospace', fontSize: 12 }}>
        No sessions found.
      </div>
    )
  }

  return (
    <div className="border border-border" style={CARD}>
      {/* Header row */}
      <div
        className="border-b border-border"
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 12,
          padding: '0 10px 6px',
          marginBottom: 6,
        }}
      >
        <span style={{ ...LABEL, flex: '1 1 auto', marginLeft: 20 }}>STRATEGY</span>
        <span style={{ ...LABEL, minWidth: 56 }}>STATUS</span>
        <span style={{ ...LABEL, minWidth: 80, textAlign: 'right' }}>CAPITAL</span>
        <span style={{ ...LABEL, minWidth: 56, textAlign: 'right' }}>PnL %</span>
      </div>

      {sorted.map((s) => (
        <SessionRow
          key={s.session_id}
          session={s}
          selected={selectedId}
          onSelect={onSelect}
        />
      ))}
    </div>
  )
}
