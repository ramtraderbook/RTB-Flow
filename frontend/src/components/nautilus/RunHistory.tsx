import type { RunStatus, RunLifecycle } from './nautilusApi'
import type { ResultClass } from './nautilusDoctrine'

interface RunHistoryProps {
  runs: RunStatus[] | undefined | null
  activeRunId: string | null
  onSelect: (runId: string) => void
  onRefresh: () => void
  /**
   * FIX-3: while a run is in flight, selecting a history row would desync runId
   * from the polled run. Rows render inert (with an explanation) when set.
   */
  disabled?: boolean
}

const STATUS_DOT: Record<RunLifecycle, string> = {
  queued: 'var(--color-neutral)',
  running: 'var(--color-tf-4h)',
  done: 'var(--color-positive)',
  error: 'var(--color-negative)',
  cancelled: 'var(--color-warning)',
}

const CLASS_TONE: Record<ResultClass, string> = {
  VALIDATED: 'var(--color-positive)',
  SCREENING: 'var(--color-warning)',
  COMPAT: 'var(--color-warning)',
  EXPERIMENTAL: 'var(--color-negative)',
  BLOCKED: 'var(--color-negative)',
}

function relativeAge(startedAt?: number): string {
  if (!startedAt) return ''
  const secs = Date.now() / 1000 - startedAt
  if (secs < 0) return 'ahora'
  if (secs < 60) return `hace ${Math.floor(secs)}s`
  if (secs < 3600) return `hace ${Math.floor(secs / 60)}m`
  if (secs < 86400) return `hace ${Math.floor(secs / 3600)}h`
  return `hace ${Math.floor(secs / 86400)}d`
}

export default function RunHistory({
  runs,
  activeRunId,
  onSelect,
  onRefresh,
  disabled = false,
}: RunHistoryProps) {
  const list = runs || []

  return (
    <div style={{ fontFamily: 'var(--font-mono)' }}>
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          marginBottom: 5,
          paddingBottom: 3,
          borderBottom: '1px solid var(--color-border)',
          color: 'var(--color-text-secondary)',
          fontSize: 11,
          letterSpacing: '0.06em',
        }}
      >
        <span>HISTORIAL DE RUNS</span>
        <button
          onClick={onRefresh}
          style={{
            background: 'transparent',
            border: '1px solid var(--color-border)',
            borderRadius: 4,
            color: 'var(--color-text-secondary)',
            fontFamily: 'var(--font-mono)',
            fontSize: 10,
            padding: '2px 8px',
            cursor: 'pointer',
            letterSpacing: '0.05em',
          }}
        >
          ACTUALIZAR
        </button>
      </div>

      {disabled && list.length > 0 && (
        <div style={{ color: 'var(--color-text-muted)', fontSize: 10, padding: '2px 4px 6px' }}>
          Terminá o cancelá el run actual para navegar el historial.
        </div>
      )}

      {list.length === 0 ? (
        <div style={{ color: 'var(--color-text-muted)', fontSize: 11, padding: '10px 4px', textAlign: 'center' }}>
          Todavía no hay runs.
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 2 }}>
          {list.map((run) => {
            const active = run.run_id === activeRunId
            const dot = STATUS_DOT[run.status] || 'var(--color-neutral)'
            const rc = run.result_class
            return (
              <button
                key={run.run_id}
                onClick={() => onSelect(run.run_id)}
                disabled={disabled}
                title={disabled ? 'Terminá o cancelá el run actual para navegar el historial.' : run.run_id}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                  width: '100%',
                  textAlign: 'left',
                  padding: '4px 6px',
                  borderRadius: 4,
                  border: active ? '1px solid var(--color-focus-ring)' : '1px solid transparent',
                  background: active ? 'var(--color-row-alt)' : 'transparent',
                  color: 'var(--color-text)',
                  fontFamily: 'var(--font-mono)',
                  fontSize: 11,
                  cursor: disabled ? 'not-allowed' : 'pointer',
                  opacity: disabled ? 0.5 : 1,
                }}
              >
                <span
                  style={{
                    flexShrink: 0,
                    width: 7,
                    height: 7,
                    borderRadius: '50%',
                    background: dot,
                  }}
                />
                <span
                  style={{
                    flex: 1,
                    minWidth: 0,
                    overflow: 'hidden',
                    textOverflow: 'ellipsis',
                    whiteSpace: 'nowrap',
                  }}
                >
                  {run.strategy || '—'}
                  {run.yaml_inline ? ' [inline]' : ''}
                </span>
                <span style={{ flexShrink: 0, color: 'var(--color-text-muted)', fontSize: 10 }}>
                  {run.date_from} → {run.date_to}
                </span>
                {rc && (
                  <span
                    style={{
                      flexShrink: 0,
                      padding: '1px 5px',
                      borderRadius: 3,
                      border: `1px solid ${CLASS_TONE[rc] || 'var(--color-border)'}`,
                      color: CLASS_TONE[rc] || 'var(--color-text-secondary)',
                      fontSize: 9,
                      fontWeight: 'bold',
                      letterSpacing: '0.05em',
                    }}
                  >
                    {rc}
                  </span>
                )}
                <span style={{ flexShrink: 0, color: 'var(--color-text-muted)', fontSize: 10, minWidth: 48, textAlign: 'right' }}>
                  {relativeAge(run.started_at)}
                </span>
              </button>
            )
          })}
        </div>
      )}
    </div>
  )
}
