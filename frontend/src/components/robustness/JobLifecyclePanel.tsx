/**
 * JobLifecyclePanel — shared live-job chrome for the three Robustness tabs:
 * a progress panel (status + spinner + elapsed clock + cancel) for a running
 * job, the reattach/expired/error banners, and an in-memory job history list
 * (GET /jobs) with click-to-load for finished runs.
 *
 * User-facing copy is Spanish (owner request for the Paso 6 Robustness UI);
 * code/comments stay English (project rule). Timestamps/durations use the
 * European formatters (formatTimestamp / formatDuration). Status colors are semantic
 * (robustnessTheme.statusChrome): a `cancelled` job is neutral, never the red
 * of a failed run.
 */
import { formatTimestamp, formatDuration } from '../../utils/formatNumber'
import {
  BORDER,
  BORDER_SUBTLE,
  PANEL_ALT,
  TEXT_SECONDARY,
  TEXT_MUTED,
  TEXT_PRIMARY,
  NEGATIVE,
  WARNING,
  NEUTRAL,
  ROW_ALT,
  MONO,
  statusChrome,
} from './robustnessTheme'
import type { UseRobustnessJob } from './useRobustnessJob'

// Beyond this, a still-running job is flagged as "unusually long" so the
// operator can tell "running 4s" apart from "stuck 40min" at a glance.
const LONG_RUN_WARN_MS = 20 * 60 * 1000

const styles = {
  jobBox: {
    background: PANEL_ALT,
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    padding: 10,
    marginTop: 8,
    fontSize: 11,
  },
  jobHeader: { display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' as const },
  statusChip: (color: string) => ({
    display: 'inline-flex',
    alignItems: 'center' as const,
    gap: 6,
    color,
    fontWeight: 'bold' as const,
    fontSize: 11,
    letterSpacing: '0.04em',
  }),
  dot: (color: string) => ({
    width: 8,
    height: 8,
    borderRadius: '50%',
    background: color,
    display: 'inline-block',
  }),
  jobId: { color: TEXT_MUTED, fontFamily: MONO, fontSize: 10 },
  elapsed: { color: TEXT_SECONDARY, fontFamily: MONO, fontSize: 11 },
  longWarn: { color: WARNING, fontSize: 10, marginTop: 4 },
  cancelBtn: {
    background: 'transparent',
    border: `1px solid ${NEGATIVE}`,
    borderRadius: 4,
    color: NEGATIVE,
    fontSize: 10,
    fontWeight: 'bold' as const,
    padding: '3px 8px',
    cursor: 'pointer',
  },
  banner: {
    color: '#fca5a5',
    background: 'rgba(239,68,68,0.08)',
    border: `1px solid ${NEGATIVE}`,
    borderRadius: 4,
    padding: '6px 10px',
    fontSize: 11,
    marginTop: 8,
  },
  expiredBanner: {
    color: WARNING,
    background: 'rgba(245,158,11,0.08)',
    border: `1px solid ${WARNING}`,
    borderRadius: 4,
    padding: '6px 10px',
    fontSize: 11,
    marginTop: 8,
  },
  infoBanner: {
    color: TEXT_SECONDARY,
    background: 'var(--color-panel-alt)',
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    padding: '6px 10px',
    fontSize: 11,
    marginTop: 8,
  },
  historyWrap: { marginTop: 10 },
  historyTitle: {
    color: TEXT_SECONDARY,
    fontSize: 10,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    marginBottom: 4,
  },
  historyHint: { color: TEXT_MUTED, fontSize: 9, marginBottom: 6, fontStyle: 'italic' as const },
  historyRow: (i: number) => ({
    display: 'flex',
    alignItems: 'center' as const,
    gap: 8,
    padding: '3px 6px',
    fontSize: 10,
    background: i % 2 === 1 ? ROW_ALT : 'transparent',
    borderBottom: `1px solid ${BORDER_SUBTLE}`,
  }),
  historyMeta: { color: TEXT_SECONDARY, fontFamily: MONO },
  historyTs: { color: TEXT_MUTED, fontFamily: MONO, marginLeft: 'auto' },
  loadBtn: {
    background: 'transparent',
    border: `1px solid ${BORDER}`,
    borderRadius: 3,
    color: TEXT_PRIMARY,
    fontSize: 9,
    padding: '1px 6px',
    cursor: 'pointer',
  },
  empty: { color: TEXT_MUTED, fontSize: 10, padding: 4 },
}

interface JobLifecyclePanelProps {
  ctrl: UseRobustnessJob
  /** For the history metadata line — 'source_dir' (Familia A) or 'strategy'. */
  metaKey: 'source_dir' | 'strategy'
}

export default function JobLifecyclePanel({ ctrl, metaKey }: JobLifecyclePanelProps) {
  const { job, expired, reattachNotice, error, isRunning, startedAt, nowTick, jobs, jobsLoaded, jobsError, cancelling } = ctrl

  const chrome = statusChrome(job?.status)
  const elapsedMs = isRunning && startedAt != null ? Math.max(0, nowTick - startedAt) : 0
  const elapsedSec = elapsedMs / 1000
  const longRunning = isRunning && elapsedMs >= LONG_RUN_WARN_MS

  const handleCancel = () => {
    const ok = window.confirm(
      `¿Cancelar el análisis en curso (${job?.job_id})? Esto termina el subproceso.`,
    )
    if (ok) ctrl.cancel()
  }

  return (
    <>
      {job && (
        <div style={styles.jobBox} data-testid="job-progress">
          <div style={styles.jobHeader}>
            <span style={styles.statusChip(chrome.color)} role="status" aria-live="polite">
              {isRunning && <span style={styles.dot(chrome.color)} aria-hidden="true" />}
              {chrome.label}
            </span>
            <span style={styles.jobId}>job_id: {job.job_id}</span>
            {isRunning && startedAt != null && (
              <span style={styles.elapsed} aria-label="tiempo transcurrido">
                transcurrido {formatDuration(elapsedSec)}
              </span>
            )}
            {isRunning && (
              <button
                type="button"
                style={styles.cancelBtn}
                onClick={handleCancel}
                disabled={cancelling}
              >
                {cancelling ? 'Cancelando…' : 'Cancelar'}
              </button>
            )}
          </div>
          {longRunning && (
            <div style={styles.longWarn}>
              Lleva un tiempo inusualmente largo ({formatDuration(elapsedSec)}); puede estar bloqueado. Considere cancelarlo.
            </div>
          )}
        </div>
      )}

      {reattachNotice && (
        <div style={styles.infoBanner} role="status" aria-live="polite">
          {reattachNotice}
        </div>
      )}

      {expired && (
        <div style={styles.expiredBanner} role="alert">
          Job no encontrado — el backend pudo haberse reiniciado (los jobs viven solo en memoria). Hay que volver a ejecutar.
        </div>
      )}

      {error && (
        <div style={styles.banner} role="alert">
          {error}
        </div>
      )}

      <div style={styles.historyWrap}>
        <div style={styles.historyTitle}>Historial de ejecuciones</div>
        <div style={styles.historyHint}>
          En memoria del backend — esta lista se pierde al reiniciar el backend.
        </div>
        {jobsError && (
          <div style={styles.banner} role="alert">
            No se pudo cargar el historial: {jobsError}
            {jobs.length > 0 ? ' — Mostrando el último historial disponible.' : ''}
          </div>
        )}
        {jobs.length === 0 ? (
          !jobsError && <div style={styles.empty}>
            {jobsLoaded ? 'Todavía no hay ejecuciones registradas.' : 'Cargando historial…'}
          </div>
        ) : (
          jobs.map((j: any, i: number) => {
            const c = statusChrome(j.status)
            const meta = j[metaKey]
            return (
              <div key={j.job_id} style={styles.historyRow(i)}>
                <span style={styles.statusChip(c.color)}>
                  <span style={styles.dot(c.color)} aria-hidden="true" />
                  {c.label}
                </span>
                {meta && <span style={styles.historyMeta}>{String(meta)}</span>}
                {j.status === 'done' && (
                  <button
                    type="button"
                    style={styles.loadBtn}
                    onClick={() => ctrl.loadHistoricalResult(j.job_id)}
                  >
                    Cargar
                  </button>
                )}
                <span style={styles.historyTs}>{formatTimestamp(j.created_at)}</span>
              </div>
            )
          })
        )}
      </div>
    </>
  )
}
