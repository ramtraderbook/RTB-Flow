/**
 * BookMeta — header strip for a Probability Book: study/version/data_range/
 * built_at/code_hash, PLUS the daily-close-freshness UX decision (design.md
 * Decision I / apply-progress Batch 4 scope): a vintage line ("datos al
 * cierre de <last data date>") and a staleness badge so the operator can
 * tell "built off yesterday's close" apart from "built off a stale range"
 * at a glance — Probability Books are NEVER live, this makes that concrete.
 *
 * `data_range` is `"{date_from}_{date_to}"` (runner.py:367, both plain
 * `YYYY-MM-DD` — no underscores inside a date component, so a single split
 * on `"_"` is unambiguous). The "last data date" is `date_to`.
 *
 * spe-ui-upgrade — renders fields the UI used to silently drop even though
 * the backend already computes/persists them (`types.py::ProbabilityBook`):
 * `global_notes` (load-bearing honesty text — data source/approximation
 * caveats, skipped-day coverage), `live_prior_day_vp` (the book's finalized
 * D-1 Value Area, the anchor of the live board), `calendar_config` (the
 * mining window the cells were computed against), and `feature_hash`
 * alongside `code_hash`. Also adds a manual refresh affordance (`onRefresh`)
 * — additive, no existing field/behavior removed.
 */
import { formatTimestamp } from '../../utils/formatNumber'
import { formatNumber } from '../../utils/format'
import { POSITIVE, WARNING, NEGATIVE, NEUTRAL, ACCENT, TEXT_SECONDARY, TEXT_MUTED, BORDER, MONO } from './setupProbabilityTheme'

const styles = {
  strip: {
    display: 'flex',
    flexWrap: 'wrap' as const,
    alignItems: 'center' as const,
    gap: 10,
    padding: '8px 10px',
    border: `1px solid ${BORDER}`,
    borderRadius: 6,
    fontSize: 10,
    marginBottom: 8,
  },
  item: { color: TEXT_SECONDARY },
  label: { color: TEXT_MUTED },
  mono: { fontFamily: MONO },
  badge: (color: string) => ({
    display: 'inline-flex',
    alignItems: 'center' as const,
    gap: 4,
    padding: '2px 8px',
    borderRadius: 4,
    fontWeight: 'bold' as const,
    color: 'white',
    background: color,
    fontSize: 9,
    letterSpacing: '0.04em',
  }),
  empty: { color: TEXT_MUTED, fontSize: 11 },
  refreshBtn: {
    marginLeft: 'auto' as const,
    background: 'transparent',
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    color: TEXT_SECONDARY,
    fontSize: 10,
    padding: '2px 8px',
    cursor: 'pointer',
  },
  notesBox: {
    border: `1px solid ${WARNING}`,
    borderRadius: 6,
    padding: '8px 10px',
    marginBottom: 8,
    fontSize: 10,
    color: TEXT_SECONDARY,
    lineHeight: 1.6,
  },
  notesTitle: { color: WARNING, fontWeight: 'bold' as const, marginBottom: 4 },
  noteLine: { marginBottom: 2 },
  vpStrip: {
    display: 'flex',
    flexWrap: 'wrap' as const,
    alignItems: 'center' as const,
    gap: 10,
    padding: '6px 10px',
    border: `1px solid ${ACCENT}`,
    borderRadius: 6,
    fontSize: 10,
    marginBottom: 8,
  },
  vpLabel: { color: TEXT_SECONDARY, fontWeight: 'bold' as const },
  calendarLine: { color: TEXT_MUTED, fontSize: 10, marginBottom: 8 },
}

interface Vintage {
  lastDataDate: string | null
  ageDays: number | null
  color: string
  label: string
}

/** green: built off yesterday's (or today's) close; amber: 2-7 days stale;
 * red: >7 days stale; neutral: unparsable `data_range`. */
function computeVintage(dataRange?: string | null): Vintage {
  if (!dataRange || !dataRange.includes('_')) {
    return { lastDataDate: null, ageDays: null, color: NEUTRAL, label: 'ANTIGÜEDAD DESCONOCIDA' }
  }
  const parts = dataRange.split('_')
  const lastDataDate = parts[parts.length - 1]
  const toMs = Date.parse(`${lastDataDate}T00:00:00Z`)
  if (Number.isNaN(toMs)) {
    return { lastDataDate: null, ageDays: null, color: NEUTRAL, label: 'ANTIGÜEDAD DESCONOCIDA' }
  }
  const todayMs = Date.parse(new Date().toISOString().slice(0, 10) + 'T00:00:00Z')
  const ageDays = Math.round((todayMs - toMs) / 86_400_000)
  if (ageDays <= 1) return { lastDataDate, ageDays, color: POSITIVE, label: 'AL DÍA' }
  if (ageDays <= 7) return { lastDataDate, ageDays, color: WARNING, label: 'DESACTUALIZADO' }
  return { lastDataDate, ageDays, color: NEGATIVE, label: 'MUY DESACTUALIZADO' }
}

interface BookMetaProps {
  book?: {
    study_id?: string | null
    study_version?: string | null
    data_range?: string | null
    built_at?: string | null
    code_hash?: string | null
    feature_hash?: string | null
    symbol?: string | null
    min_n?: number | null
    global_notes?: string[] | null
    calendar_config?: Record<string, unknown> | null
    live_prior_day_vp?: { vah: number; val: number; vpoc: number; source_date: string } | null
  } | null
  /** spe-ui-upgrade — manual refresh affordance (`refetch` already exists
   * on `useBookDetail`, just wasn't wired to any button). Optional so
   * existing callers/tests that don't pass it keep rendering unchanged. */
  onRefresh?: () => void
}

/** `calendar_config` keys vary by study (`gap_min_bps`, `ib_minutes`,
 * `overnight_minutes`, `gap_reference`, …) — rendered generically as
 * `key: value` pairs so a new key added on the backend shows up without a
 * frontend change (never a hardcoded field list going stale). */
function CalendarConfigLine({ config }: { config?: Record<string, unknown> | null }) {
  if (!config || Object.keys(config).length === 0) return null
  const parts = Object.entries(config).map(([k, v]) => `${k}=${String(v)}`)
  return (
    <div style={styles.calendarLine} data-testid="book-meta-calendar-config">
      <span style={styles.label}>calendar_config: </span>
      <span style={styles.mono}>{parts.join(' · ')}</span>
    </div>
  )
}

export default function BookMeta({ book, onRefresh }: BookMetaProps) {
  if (!book) {
    return <div style={styles.empty}>No hay Probability Book seleccionada.</div>
  }

  const vintage = computeVintage(book.data_range)
  const shortHash = book.code_hash ? book.code_hash.slice(0, 8) : '—'
  const shortFeatureHash = book.feature_hash ? book.feature_hash.slice(0, 8) : '—'
  const notes = book.global_notes || []
  const vp = book.live_prior_day_vp

  return (
    <div data-testid="book-meta-wrap">
      {notes.length > 0 && (
        <div className="bg-panel" style={styles.notesBox} data-testid="book-meta-global-notes">
          <div style={styles.notesTitle}>Notas del libro (honestidad de datos)</div>
          {notes.map((note, i) => (
            <div key={i} style={styles.noteLine}>
              {note}
            </div>
          ))}
        </div>
      )}

      {vp && (
        <div className="bg-panel" style={styles.vpStrip} data-testid="book-meta-live-prior-day-vp">
          <span style={styles.vpLabel}>Value Area D-1 (ancla del board en vivo):</span>
          <span style={styles.item}>
            <span style={styles.label}>VAH: </span>
            <span style={styles.mono}>{formatNumber(vp.vah)}</span>
          </span>
          <span style={styles.item}>
            <span style={styles.label}>VAL: </span>
            <span style={styles.mono}>{formatNumber(vp.val)}</span>
          </span>
          <span style={styles.item}>
            <span style={styles.label}>VPOC: </span>
            <span style={styles.mono}>{formatNumber(vp.vpoc)}</span>
          </span>
          <span style={styles.item}>
            <span style={styles.label}>fecha origen: </span>
            <span style={styles.mono}>{vp.source_date}</span>
          </span>
        </div>
      )}

      <CalendarConfigLine config={book.calendar_config} />

      <div className="bg-panel" style={styles.strip} data-testid="book-meta">
        <span style={styles.item}>
          <span style={styles.label}>study: </span>
          <span style={styles.mono}>{book.study_id || '—'}</span>
        </span>
        <span style={styles.item}>
          <span style={styles.label}>study_version: </span>
          <span style={styles.mono}>{book.study_version || '—'}</span>
        </span>
        <span style={styles.item}>
          <span style={styles.label}>data_range: </span>
          <span style={styles.mono}>{book.data_range || '—'}</span>
        </span>
        <span style={styles.item}>
          <span style={styles.label}>built_at: </span>
          <span style={styles.mono}>{formatTimestamp(book.built_at)}</span>
        </span>
        <span style={styles.item}>
          <span style={styles.label}>code_hash: </span>
          <span style={styles.mono}>{shortHash}</span>
        </span>
        <span style={styles.item}>
          <span style={styles.label}>feature_hash: </span>
          <span style={styles.mono}>{shortFeatureHash}</span>
        </span>
        <span style={styles.item}>
          datos al cierre de{' '}
          <span style={styles.mono}>{vintage.lastDataDate || '—'}</span>
        </span>
        <span style={styles.badge(vintage.color)}>{vintage.label}</span>
        {onRefresh && (
          <button type="button" style={styles.refreshBtn} onClick={onRefresh} data-testid="book-meta-refresh">
            ⟳ Actualizar
          </button>
        )}
      </div>
    </div>
  )
}
