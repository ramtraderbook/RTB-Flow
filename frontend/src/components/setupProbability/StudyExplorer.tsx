/**
 * StudyExplorer — filter by study/family, browse a Probability Book's cells
 * in a table, click a row to drill into `CellDetail` (spec.md "Scenario
 * Board and Study Explorer UI").
 *
 * Honest empty state (spec.md "UI shows actionable empty state"): when a
 * study has no built book yet, names `download_history.py` /
 * `build_cache_nautilus.py` (data prerequisites) AND points at the
 * Books/Build tab — never a blank table pretending there is simply no edge.
 *
 * spe-dynamic-conditional-probabilities — a book's `cells` array (Study
 * A/B/C) now mixes BASE (unconditional) cells with dynamic/sequential
 * (conditional) ones, told apart by the `f"{context}|{precondition}::
 * {outcome_key}"` `|` convention (`stats/conditional.py`). Browsed as two
 * SEPARATE, clearly-labeled tables under the same book rather than one
 * mixed list, so a conditional cell is never mistaken for the base one it
 * derives from.
 */
import { useMemo, useState } from 'react'
import { formatNumber } from '../../utils/format'
import { StatusPill } from './InsufficientDataBadge'
import BookMeta from './BookMeta'
import CellDetail from './CellDetail'
import { isConditionalCellKey, preconditionLabel, outcomeLabel } from './conditionalLabels'
import {
  useStudies,
  useBooks,
  useBookDetail,
  useCellDetail,
  type NormalizedCell,
} from '../../hooks/useSetupProbability'
import {
  TEXT_MUTED,
  TEXT_SECONDARY,
  TEXT_PRIMARY,
  BORDER,
  ROW_ALT,
  MONO,
  INPUT_BG,
  ACCENT,
} from './setupProbabilityTheme'

const styles = {
  wrap: { display: 'flex', flexDirection: 'column' as const, gap: 8 },
  filterRow: { display: 'flex', gap: 8, alignItems: 'center' as const, flexWrap: 'wrap' as const },
  field: { display: 'flex', gap: 6, alignItems: 'center' as const },
  label: { color: TEXT_SECONDARY, fontSize: 10 },
  select: {
    background: INPUT_BG,
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    color: TEXT_PRIMARY,
    fontSize: 11,
    padding: '4px 6px',
    minWidth: 200,
  },
  layout: { display: 'grid', gridTemplateColumns: '1.3fr 1fr', gap: 10, alignItems: 'start' as const },
  tableWrap: { overflowX: 'auto' as const, maxHeight: 420, overflowY: 'auto' as const },
  table: { width: '100%', borderCollapse: 'collapse' as const, fontSize: 10 },
  th: {
    textAlign: 'left' as const,
    color: TEXT_MUTED,
    fontWeight: 'bold' as const,
    padding: '4px 6px',
    borderBottom: `1px solid ${BORDER}`,
    whiteSpace: 'nowrap' as const,
    position: 'sticky' as const,
    top: 0,
    background: '#111827',
  },
  td: {
    color: TEXT_PRIMARY,
    padding: '4px 6px',
    borderBottom: `1px solid ${BORDER}`,
    whiteSpace: 'nowrap' as const,
    fontFamily: MONO,
  },
  rowAlt: { background: ROW_ALT },
  rowClickable: { cursor: 'pointer' },
  rowSelected: { outline: '1px solid #a78bfa' },
  empty: { color: TEXT_MUTED, fontSize: 11, padding: 12 },
  actionable: {
    border: `1px dashed ${BORDER}`,
    borderRadius: 6,
    padding: 12,
    color: TEXT_SECONDARY,
    fontSize: 11,
    lineHeight: 1.6,
  },
  code: { fontFamily: MONO, color: TEXT_PRIMARY },
  // spe-dynamic-conditional-probabilities
  sectionTitle: {
    color: TEXT_SECONDARY,
    fontSize: 10,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    margin: '10px 0 4px',
  },
  sectionNote: { color: TEXT_MUTED, fontSize: 9, fontStyle: 'italic' as const, marginBottom: 4 },
  conditionalRowBadge: {
    display: 'inline-block',
    padding: '1px 5px',
    borderRadius: 3,
    fontSize: 8,
    fontWeight: 'bold' as const,
    letterSpacing: '0.03em',
    color: 'white',
    background: ACCENT,
    marginRight: 6,
  },
}

function formatProbability(p: number | null | undefined): string {
  if (p == null || Number.isNaN(p)) return '—'
  return formatNumber(p * 100, 1) + '%'
}

/** Shared row-renderer for both the base-cells and conditional-cells
 * tables (spe-dynamic-conditional-probabilities) — identical columns, only
 * the conditional table additionally tags each row with a small badge and
 * shows the precondition/outcome breakdown instead of the raw cell_key
 * shorthand. */
function CellTable({
  cells,
  conditional,
  selectedCellKey,
  onSelect,
}: {
  cells: NormalizedCell[]
  conditional: boolean
  selectedCellKey: string | null
  onSelect: (cellKey: string) => void
}) {
  return (
    <div style={styles.tableWrap}>
      <table style={styles.table}>
        <thead>
          <tr>
            <th style={styles.th}>{conditional ? 'condición → resultado' : 'cell_key'}</th>
            <th style={styles.th}>N</th>
            <th style={styles.th}>P̂</th>
            <th style={styles.th}>CI</th>
            <th style={styles.th}>status</th>
          </tr>
        </thead>
        <tbody>
          {cells.map((c: NormalizedCell, i: number) => (
            <tr
              key={c.cell_key}
              style={{
                ...(i % 2 === 1 ? styles.rowAlt : undefined),
                ...styles.rowClickable,
                ...(selectedCellKey === c.cell_key ? styles.rowSelected : undefined),
              }}
              onClick={() => onSelect(c.cell_key)}
              data-testid={`cell-row-${c.cell_key}`}
            >
              <td style={styles.td}>
                {conditional && <span style={styles.conditionalRowBadge}>COND</span>}
                {conditional ? (
                  <span title={c.cell_key}>
                    {preconditionLabel(c.precondition)} → {outcomeLabel(c.outcome_key)}
                  </span>
                ) : (
                  c.cell_key
                )}
              </td>
              <td style={styles.td}>{formatNumber(c.n, 0)}</td>
              <td style={styles.td}>{c.status === 'INSUFFICIENT_DATA' ? '—' : formatProbability(c.p_hat)}</td>
              <td style={styles.td}>
                {c.status === 'INSUFFICIENT_DATA'
                  ? '—'
                  : `[${formatProbability(c.ci_low)} – ${formatProbability(c.ci_high)}]`}
              </td>
              <td style={styles.td}>
                <StatusPill status={c.status} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export default function StudyExplorer() {
  const { studies, loading: studiesLoading, error: studiesError } = useStudies()
  const [familyFilter, setFamilyFilter] = useState<string>('all')
  const [studyId, setStudyId] = useState<string>('')
  const [selectedCellKey, setSelectedCellKey] = useState<string | null>(null)

  const families = useMemo(() => {
    const set = new Set(studies.map((s) => s.family).filter(Boolean))
    return Array.from(set)
  }, [studies])

  const filteredStudies = useMemo(
    () => (familyFilter === 'all' ? studies : studies.filter((s) => s.family === familyFilter)),
    [studies, familyFilter],
  )

  // Keep the selected study valid as the family filter narrows the list.
  const effectiveStudyId = filteredStudies.some((s) => s.id === studyId) ? studyId : filteredStudies[0]?.id || ''

  const { books, loading: booksLoading } = useBooks(effectiveStudyId || null)
  const latestBookId = books[0]?.book_id || null
  const { book, cells, loading: bookLoading, error: bookError } = useBookDetail(latestBookId, 1, 200)
  const { cell: detailCell, loading: cellLoading, error: cellError } = useCellDetail(
    selectedCellKey ? effectiveStudyId : null,
    selectedCellKey,
  )

  const currentStudy = studies.find((s) => s.id === effectiveStudyId)

  // spe-dynamic-conditional-probabilities — split the book's mixed
  // base+conditional cells into two browsable groups (module docstring).
  const baseCells = useMemo(() => cells.filter((c) => !isConditionalCellKey(c.cell_key)), [cells])
  const conditionalCells = useMemo(() => cells.filter((c) => isConditionalCellKey(c.cell_key)), [cells])

  return (
    <div style={styles.wrap}>
      <div style={styles.filterRow}>
        <div style={styles.field}>
          <label htmlFor="spe-family" style={styles.label}>
            Familia:
          </label>
          <select
            id="spe-family"
            style={styles.select}
            value={familyFilter}
            onChange={(e) => {
              setFamilyFilter(e.target.value)
              setSelectedCellKey(null)
            }}
          >
            <option value="all">Todas</option>
            {families.map((f) => (
              <option key={f} value={f}>
                {f}
              </option>
            ))}
          </select>
        </div>
        <div style={styles.field}>
          <label htmlFor="spe-study" style={styles.label}>
            Estudio:
          </label>
          <select
            id="spe-study"
            style={styles.select}
            value={effectiveStudyId}
            onChange={(e) => {
              setStudyId(e.target.value)
              setSelectedCellKey(null)
            }}
            disabled={studiesLoading || filteredStudies.length === 0}
          >
            {filteredStudies.map((s) => (
              <option key={s.id} value={s.id}>
                {s.id} — {s.description}
              </option>
            ))}
          </select>
        </div>
      </div>

      {studiesError && (
        <div style={{ color: '#fca5a5', fontSize: 11 }} role="alert">
          {studiesError}
        </div>
      )}

      {!studiesLoading && filteredStudies.length === 0 && (
        <div style={styles.empty}>No hay estudios registrados para esta familia.</div>
      )}

      {effectiveStudyId && !booksLoading && books.length === 0 && (
        <div style={styles.actionable} data-testid="study-explorer-empty">
          Todavía no hay una Probability Book construida para <span style={styles.code}>{effectiveStudyId}</span>.
          Pasos siguientes: (1) verificar que la data histórica esté descargada con{' '}
          <span style={styles.code}>scripts/download_history.py</span> y el cache Cribado con{' '}
          <span style={styles.code}>scripts/build_cache_nautilus.py</span>; (2) construir el libro desde la pestaña{' '}
          <strong>Books/Build</strong> de este panel.
        </div>
      )}

      {book && (
        <div style={styles.layout}>
          <div>
            <BookMeta book={book} />
            {bookError && (
              <div style={{ color: '#fca5a5', fontSize: 11, marginBottom: 6 }} role="alert">
                {bookError}
              </div>
            )}
            {bookLoading ? (
              <div style={styles.empty}>Cargando celdas…</div>
            ) : cells.length === 0 ? (
              <div style={styles.empty}>El libro no tiene celdas.</div>
            ) : (
              <>
                <div style={styles.sectionTitle} data-testid="study-explorer-base-section">
                  Celdas base ({baseCells.length})
                </div>
                {baseCells.length === 0 ? (
                  <div style={styles.empty}>Sin celdas base.</div>
                ) : (
                  <CellTable
                    cells={baseCells}
                    conditional={false}
                    selectedCellKey={selectedCellKey}
                    onSelect={setSelectedCellKey}
                  />
                )}

                {conditionalCells.length > 0 && (
                  <>
                    <div style={styles.sectionTitle} data-testid="study-explorer-conditional-section">
                      Celdas condicionales — dinámico/secuencial ({conditionalCells.length})
                    </div>
                    <div style={styles.sectionNote}>
                      Probabilidad que se ACTUALIZA intradía una vez que la precondición ya ocurrió
                      (ej.: dado que hoy ya tocó ONL, P(también tocar ONH)) — distinta de la celda base
                      de arriba, que es la probabilidad al abrir la sesión.
                    </div>
                    <CellTable
                      cells={conditionalCells}
                      conditional
                      selectedCellKey={selectedCellKey}
                      onSelect={setSelectedCellKey}
                    />
                  </>
                )}
              </>
            )}
          </div>

          <CellDetail
            cell={detailCell}
            studyId={effectiveStudyId}
            studyFamily={currentStudy?.family}
            loading={cellLoading}
            error={cellError}
          />
        </div>
      )}
    </div>
  )
}
