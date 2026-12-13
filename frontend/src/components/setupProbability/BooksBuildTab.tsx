/**
 * BooksBuildTab — launch form + job lifecycle chrome for `POST
 * /api/research/books/build` (a `.venv-nautilus` subprocess, design.md
 * Decision G). Same spirit as `robustness/JobLifecyclePanel.tsx`
 * (status chip + elapsed clock + cancel + in-memory history) adapted to
 * `useBookBuildJob`'s status vocabulary (`queued|running|completed|failed|
 * cancelled`, no separate `/result` endpoint — the job dict itself carries
 * `book_id` once done).
 *
 * spe-ui-explainers - explanatory detail only, no functional change: (1)
 * the onboarding text is expanded to explain what this module does, WHEN a
 * trader actually needs it (most days: never - books rebuild themselves at
 * daily close), and why it can take a while; (2) title= tooltips on the
 * Estudio/Seed/min_n fields (Fuente already had one); (3) a shared "Como
 * leo esto?" help panel (./HelpPanel), hidden by default.
 */
import { useState } from 'react'
import { useStudies, useBookBuildJob } from '../../hooks/useSetupProbability'
import { formatDuration } from '../../utils/formatNumber'
import HelpPanel from './HelpPanel'
import { jobStatusChrome, BORDER, INPUT_BG, TEXT_PRIMARY, TEXT_SECONDARY, TEXT_MUTED, PANEL_ALT, ROW_ALT, MONO, NEGATIVE, WARNING, CHROME_ACCENT } from './setupProbabilityTheme'

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/

const styles = {
  onboard: {
    background: 'var(--color-panel-alt)',
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    padding: '8px 10px',
    marginBottom: 10,
    fontSize: 10,
    color: TEXT_SECONDARY,
    lineHeight: 1.5,
  },
  formRow: { display: 'flex', gap: 8, alignItems: 'center' as const, marginBottom: 6, flexWrap: 'wrap' as const },
  field: { display: 'flex', gap: 6, alignItems: 'center' as const },
  label: { color: TEXT_SECONDARY, fontSize: 10 },
  input: {
    background: INPUT_BG,
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    color: TEXT_PRIMARY,
    fontSize: 11,
    padding: '4px 6px',
    width: 130,
  },
  select: {
    background: INPUT_BG,
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    color: TEXT_PRIMARY,
    fontSize: 11,
    padding: '4px 6px',
    width: 220,
  },
  fieldError: { color: '#fca5a5', fontSize: 10, marginTop: -2, marginBottom: 4 },
  btn: {
    background: CHROME_ACCENT,
    border: 'none',
    borderRadius: 4,
    color: 'white',
    fontSize: 11,
    fontWeight: 'bold' as const,
    padding: '5px 10px',
    cursor: 'pointer',
  },
  jobBox: {
    background: PANEL_ALT,
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    padding: 10,
    marginTop: 8,
    fontSize: 11,
  },
  jobHeader: { display: 'flex', alignItems: 'center' as const, gap: 10, flexWrap: 'wrap' as const },
  statusChip: (color: string) => ({
    display: 'inline-flex',
    alignItems: 'center' as const,
    gap: 6,
    color,
    fontWeight: 'bold' as const,
    fontSize: 11,
    letterSpacing: '0.04em',
  }),
  dot: (color: string) => ({ width: 8, height: 8, borderRadius: '50%', background: color, display: 'inline-block' }),
  jobId: { color: TEXT_MUTED, fontFamily: MONO, fontSize: 10 },
  elapsed: { color: TEXT_SECONDARY, fontFamily: MONO, fontSize: 11 },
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
  bookIdLine: { color: TEXT_PRIMARY, fontFamily: MONO, fontSize: 11, marginTop: 6 },
  historyWrap: { marginTop: 10 },
  historyTitle: {
    color: TEXT_SECONDARY,
    fontSize: 10,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    marginBottom: 4,
  },
  historyRow: (i: number) => ({
    display: 'flex',
    alignItems: 'center' as const,
    gap: 8,
    padding: '3px 6px',
    fontSize: 10,
    background: i % 2 === 1 ? ROW_ALT : 'transparent',
    borderBottom: `1px solid ${BORDER}`,
  }),
  historyMeta: { color: TEXT_SECONDARY, fontFamily: MONO },
  empty: { color: TEXT_MUTED, fontSize: 10, padding: 4 },
}

function validateDateRange(from: string, to: string): string | null {
  if (!DATE_RE.test(from)) return 'date_from debe ser una fecha (YYYY-MM-DD)'
  if (!DATE_RE.test(to)) return 'date_to debe ser una fecha (YYYY-MM-DD)'
  if (from > to) return 'date_from debe ser anterior o igual a date_to'
  return null
}

export default function BooksBuildTab() {
  const { studies } = useStudies()
  const ctrl = useBookBuildJob()

  const [studyId, setStudyId] = useState('B')
  const [dateFrom, setDateFrom] = useState('')
  const [dateTo, setDateTo] = useState('')
  const [seed, setSeed] = useState('1')
  const [symbol, setSymbol] = useState('btcusdt')
  const [minN, setMinN] = useState('50')
  // spe-ui-upgrade — `research_routes.py::BookBuildBody.source` was already
  // accepted server-side (R2-7) but never reachable from this form. Default
  // "klines" matches `runner.build_book`'s own default.
  const [source, setSource] = useState('klines')

  const { job, jobs, error, formError, setFormError, expired, reattachNotice, busy, cancelling, isRunning, startedAt, nowTick } = ctrl

  const handleLaunch = async () => {
    setFormError(null)
    if (!studyId) return setFormError('study_id es obligatorio')
    const dateErr = validateDateRange(dateFrom.trim(), dateTo.trim())
    if (dateErr) return setFormError(dateErr)
    const seedNum = parseInt(seed, 10)
    const minNNum = parseInt(minN, 10)
    if (!/^\d+$/.test(seed) || Number.isNaN(seedNum)) return setFormError('seed debe ser un entero >= 0')
    if (!/^\d+$/.test(minN) || Number.isNaN(minNNum) || minNNum < 1) return setFormError('min_n debe ser un entero >= 1')

    await ctrl.launch({
      study_id: studyId,
      date_from: dateFrom.trim(),
      date_to: dateTo.trim(),
      seed: seedNum,
      symbol: symbol.trim() || 'btcusdt',
      min_n: minNNum,
      source,
    })
  }

  const chrome = jobStatusChrome(job?.status)
  const elapsedMs = isRunning && startedAt != null ? Math.max(0, nowTick - startedAt) : 0

  return (
    <>
      <div style={styles.onboard}>
        <strong>Books/Build</strong> construye (o reconstruye) una Probability Book — la tabla de
        probabilidades de un estudio sobre un rango de fechas. Normalmente <strong>NO</strong> necesitás
        usarlo: los books se reconstruyen solos al cierre de cada día. Usalo si querés un rango o estudio
        puntual, o probar el modo <code>klines+flow</code> (con confirmación de order-flow del Cribado).
        Corre como subproceso en <code>.venv-nautilus</code> — puede tardar minutos. Requiere data
        histórica descargada (<code>scripts/download_history.py</code>) y, para algunos estudios, el
        cache Cribado (<code>scripts/build_cache_nautilus.py</code>).
      </div>

      {/* spe-ui-explainers — collapsible help, hidden by default. */}
      <div style={{ marginBottom: 8 }}>
        <HelpPanel testIdPrefix="books-build" />
      </div>

      <div style={styles.formRow}>
        <div style={styles.field}>
          <label htmlFor="spb-study" style={styles.label} title="El estudio para el que se construye el libro (ver Study Explorer para el detalle de cada uno)">
            Estudio:
          </label>
          <select
            id="spb-study"
            style={styles.select}
            value={studyId}
            onChange={(e) => setStudyId(e.target.value)}
            disabled={isRunning}
          >
            {(studies.length > 0 ? studies : [{ id: 'B', description: 'Prior-Day Value Area' } as any]).map((s) => (
              <option key={s.id} value={s.id}>
                {s.id} — {s.description}
              </option>
            ))}
          </select>
        </div>
        <div style={styles.field}>
          <label htmlFor="spb-source" style={styles.label}>
            Fuente:
          </label>
          <select
            id="spb-source"
            style={styles.select}
            value={source}
            onChange={(e) => setSource(e.target.value)}
            disabled={isRunning}
            title="klines: solo klines_1m (rápido, sin order-flow). klines+flow: agrega confirmación de volumen/delta donde el rango esté cacheado en Cribado. cache: reutiliza el cache Cribado existente."
          >
            <option value="klines">klines — solo klines_1m (default)</option>
            <option value="klines+flow">klines+flow — + confirmación order-flow (Cribado)</option>
            <option value="cache">cache — reutiliza cache Cribado</option>
          </select>
        </div>
      </div>

      <div style={styles.formRow}>
        <div style={styles.field}>
          <label htmlFor="spb-from" style={styles.label}>
            Desde:
          </label>
          <input
            id="spb-from"
            style={styles.input}
            type="text"
            value={dateFrom}
            onChange={(e) => setDateFrom(e.target.value)}
            placeholder="2026-01-01"
            disabled={isRunning}
          />
        </div>
        <div style={styles.field}>
          <label htmlFor="spb-to" style={styles.label}>
            Hasta:
          </label>
          <input
            id="spb-to"
            style={styles.input}
            type="text"
            value={dateTo}
            onChange={(e) => setDateTo(e.target.value)}
            placeholder="2026-06-30"
            disabled={isRunning}
          />
        </div>
      </div>

      <div style={styles.formRow}>
        <div style={styles.field}>
          <label htmlFor="spb-seed" style={styles.label} title="Semilla para cualquier muestreo aleatorio interno del build — misma seed + mismos datos = mismo resultado (reproducible)">
            Seed:
          </label>
          <input
            id="spb-seed"
            style={styles.input}
            type="number"
            value={seed}
            onChange={(e) => setSeed(e.target.value)}
            disabled={isRunning}
          />
        </div>
        <div style={styles.field}>
          <label htmlFor="spb-symbol" style={styles.label}>
            Símbolo:
          </label>
          <input
            id="spb-symbol"
            style={styles.input}
            type="text"
            value={symbol}
            onChange={(e) => setSymbol(e.target.value)}
            disabled={isRunning}
          />
        </div>
        <div style={styles.field}>
          <label htmlFor="spb-minn" style={styles.label} title="Tamaño de muestra mínimo para que una celda sea OK — por debajo de este N, la celda queda DATOS INSUFICIENTES en vez de mostrar un P̂ poco confiable">
            min_n:
          </label>
          <input
            id="spb-minn"
            style={styles.input}
            type="number"
            value={minN}
            onChange={(e) => setMinN(e.target.value)}
            disabled={isRunning}
          />
        </div>
      </div>

      {formError && (
        <div style={styles.fieldError} role="alert">
          {formError}
        </div>
      )}

      <div style={styles.formRow}>
        <button style={styles.btn} onClick={handleLaunch} disabled={busy || isRunning}>
          Construir libro
        </button>
      </div>

      {job && (
        <div style={styles.jobBox} data-testid="build-job-progress">
          <div style={styles.jobHeader}>
            <span style={styles.statusChip(chrome.color)} role="status" aria-live="polite">
              {isRunning && <span style={styles.dot(chrome.color)} aria-hidden="true" />}
              {chrome.label}
            </span>
            <span style={styles.jobId}>job_id: {job.job_id}</span>
            {isRunning && startedAt != null && (
              <span style={styles.elapsed} aria-label="tiempo transcurrido">
                transcurrido {formatDuration(elapsedMs / 1000)}
              </span>
            )}
            {isRunning && (
              <button type="button" style={styles.cancelBtn} onClick={() => ctrl.cancel()} disabled={cancelling}>
                {cancelling ? 'Cancelando…' : 'Cancelar'}
              </button>
            )}
          </div>
          {job.status === 'completed' && job.book_id && (
            <div style={styles.bookIdLine}>book_id: {job.book_id} — visible en Study Explorer</div>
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
          Job no encontrado — el backend pudo haberse reiniciado (los jobs viven solo en memoria).
        </div>
      )}
      {error && (
        <div style={styles.banner} role="alert">
          {error}
        </div>
      )}

      <div style={styles.historyWrap}>
        <div style={styles.historyTitle}>Historial de builds</div>
        {jobs.length === 0 ? (
          <div style={styles.empty}>Todavía no hay builds registrados.</div>
        ) : (
          jobs.map((j: any, i: number) => {
            const c = jobStatusChrome(j.status)
            return (
              <div key={j.job_id} style={styles.historyRow(i)}>
                <span style={styles.statusChip(c.color)}>
                  <span style={styles.dot(c.color)} aria-hidden="true" />
                  {c.label}
                </span>
                <span style={styles.historyMeta}>
                  {j.study_id} {j.date_from}..{j.date_to}
                </span>
                {j.book_id && <span style={styles.historyMeta}>{j.book_id}</span>}
              </div>
            )
          })
        )}
      </div>
    </>
  )
}
