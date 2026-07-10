/**
 * RunProgress — the live status of a launched backtest.
 *
 * Shows the lifecycle badge, what is running, a progress bar with an honest
 * (clearly labelled) ETA, the backend status message, any error, and an
 * auto-scrolled tail of the run log.
 */

import { useEffect, useRef } from 'react'
import type { RunStatus, RunLifecycle } from './nautilusApi'

interface RunProgressProps {
  status: RunStatus
}

const STATUS_TONE: Record<RunLifecycle, string> = {
  queued: 'var(--color-neutral)',
  running: 'var(--color-tf-4h)',
  done: 'var(--color-positive)',
  error: 'var(--color-negative)',
  cancelled: 'var(--color-warning)',
}

/** Etiqueta en español para cada estado del ciclo de vida del run. */
const STATUS_LABEL: Record<RunLifecycle, string> = {
  queued: 'EN COLA',
  running: 'CORRIENDO',
  done: 'LISTO',
  error: 'ERROR',
  cancelled: 'CANCELADO',
}

/** Linear ETA from progress and elapsed time. Honest below 5%: unknown. */
function estimateRemaining(pct: number | undefined, elapsed: number | null | undefined): string {
  if (pct == null || pct < 5 || !elapsed || elapsed <= 0) return '—'
  const remaining = elapsed * ((100 - pct) / pct)
  if (!Number.isFinite(remaining) || remaining <= 0) return '—'
  if (remaining < 60) return `~${Math.round(remaining)}s`
  const mins = Math.floor(remaining / 60)
  const secs = Math.round(remaining % 60)
  return `~${mins}m ${secs}s`
}

export default function RunProgress({ status }: RunProgressProps) {
  const logRef = useRef<HTMLDivElement | null>(null)

  // Auto-scroll the log tail to the newest line.
  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight
  }, [status.log_tail])

  const tone = STATUS_TONE[status.status] || 'var(--color-neutral)'
  const pct = status.progress_pct ?? 0
  const isError = status.status === 'error'
  const active = status.status === 'running' || status.status === 'queued'
  const eta = active ? estimateRemaining(status.progress_pct, status.elapsed_seconds) : '—'

  return (
    <div style={{ fontFamily: 'var(--font-mono)', marginBottom: 12 }}>
      <div
        style={{
          marginBottom: 6,
          paddingBottom: 3,
          borderBottom: '1px solid var(--color-border)',
          color: 'var(--color-text-secondary)',
          fontSize: 11,
          letterSpacing: '0.06em',
        }}
      >
        ESTADO
      </div>

      <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
        <span
          style={{
            display: 'inline-block',
            padding: '2px 8px',
            borderRadius: 4,
            border: `1px solid ${tone}`,
            color: tone,
            fontSize: 10,
            fontWeight: 'bold',
            letterSpacing: '0.1em',
          }}
        >
          {STATUS_LABEL[status.status] || status.status.toUpperCase()}
        </span>
        <span style={{ color: 'var(--color-text-muted)', fontSize: 10 }}>
          {status.strategy}
          {status.yaml_inline ? ' [inline]' : ''} · {status.date_from} → {status.date_to}
        </span>
      </div>

      <div
        style={{
          height: 5,
          borderRadius: 3,
          background: 'var(--color-row-alt)',
          overflow: 'hidden',
        }}
      >
        <div
          style={{
            height: '100%',
            width: `${Math.min(100, Math.max(0, pct))}%`,
            background: pct < 100 ? 'var(--color-tf-4h)' : 'var(--color-positive)',
            transition: 'width 0.5s ease',
          }}
        />
      </div>

      <div style={{ color: 'var(--color-text-muted)', fontSize: 10, marginTop: 3 }}>
        {pct.toFixed(0)}%
        {status.elapsed_seconds ? ` · ${status.elapsed_seconds}s transcurridos` : ''}
        {active ? ` · ${eta} restante (estimado)` : ''}
      </div>

      {status.status_message && (
        <div style={{ color: 'var(--color-text-secondary)', fontSize: 10, marginTop: 3 }}>
          {status.status_message}
        </div>
      )}

      {isError && status.error_msg && (
        <div
          style={{
            color: 'var(--color-negative)',
            fontSize: 10,
            marginTop: 5,
            padding: '5px 8px',
            borderRadius: 4,
            border: '1px solid var(--color-negative)',
            whiteSpace: 'pre-wrap',
          }}
        >
          {status.error_msg}
        </div>
      )}

      {status.log_tail && (
        <div
          ref={logRef}
          style={{
            marginTop: 8,
            padding: '6px 8px',
            borderRadius: 4,
            border: '1px solid var(--color-border)',
            background: 'var(--color-panel-alt)',
            color: 'var(--color-text-muted)',
            fontSize: 10,
            lineHeight: 1.5,
            whiteSpace: 'pre-wrap',
            maxHeight: 150,
            overflowY: 'auto',
          }}
        >
          {status.log_tail}
        </div>
      )}
    </div>
  )
}
