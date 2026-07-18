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
 */
import { formatTimestamp } from '../../utils/formatNumber'
import { POSITIVE, WARNING, NEGATIVE, NEUTRAL, TEXT_SECONDARY, TEXT_MUTED, BORDER, MONO } from './setupProbabilityTheme'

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
    symbol?: string | null
    min_n?: number | null
  } | null
}

export default function BookMeta({ book }: BookMetaProps) {
  if (!book) {
    return <div style={styles.empty}>No hay Probability Book seleccionada.</div>
  }

  const vintage = computeVintage(book.data_range)
  const shortHash = book.code_hash ? book.code_hash.slice(0, 8) : '—'

  return (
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
        datos al cierre de{' '}
        <span style={styles.mono}>{vintage.lastDataDate || '—'}</span>
      </span>
      <span style={styles.badge(vintage.color)}>{vintage.label}</span>
    </div>
  )
}
