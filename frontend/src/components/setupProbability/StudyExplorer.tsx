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
 *
 * spe-ui-upgrade — adds: (1) column-header tooltips + a small "¿Qué es
 * P̂/N/CI?" glossary so the honesty vocabulary (P̂/N/CI/OK/INSUFFICIENT_DATA/
 * DEGRADED/STALE/wilson/confirmado) is explained in-panel; (2) a manual
 * refresh button (`refetch` already existed on the hooks, just wasn't
 * wired); (3) pagination — the API's `pagination{page,page_size,
 * total_cells}` object used to be silently ignored (hardcoded page=1/
 * size=200), truncating any book with >200 cells without any indication.
 *
 * spe-ui-upgrade FRONT 2 (data-viz) — each row now carries a compact
 * `ProbabilityCIBar` (`./charts/ProbabilityCIBar`) as an ADDITIONAL "gráfico"
 * column, alongside — never replacing — the existing exact-number columns
 * (the table stays the honest "table view" alternative, identity never
 * color-only). `CellDetail` is fed this book's own `cells` (for outcome-
 * comparison siblings) and, for Study F, its unstratified month buckets
 * (`chartData.ts`).
 *
 * spe-ui-explainers — EXPLANATORY DETAIL only, no functional change: (1) a
 * concise Spanish 1-2 line summary of the selected study (`studySummaries.ts`)
 * next to the picker, so a trader isn't left decoding the raw English
 * `description` field alone; (2) a shared "¿Cómo leo esto?" help panel
 * (`./HelpPanel`), hidden by default, ADDITIONAL to the existing focused
 * "¿Qué es P̂/N/CI?" legend (kept unchanged).
 */
import { useMemo, useState } from 'react'
import { formatNumber } from '../../utils/format'
import { StatusPill } from './InsufficientDataBadge'
import BookMeta from './BookMeta'
import CellDetail from './CellDetail'
import HelpPanel from './HelpPanel'
import { studySummaryFor } from './studySummaries'
import ProbabilityCIBar, { formatProbability } from './charts/ProbabilityCIBar'
import { buildSeasonalBuckets } from './chartData'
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

const BOOK_PAGE_SIZE = 200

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
    background: 'var(--color-panel)',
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
  rowSelected: { outline: '1px solid var(--color-focus-ring)' },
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
  // spe-ui-upgrade
  refreshBtn: {
    background: 'transparent',
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    color: TEXT_SECONDARY,
    fontSize: 10,
    padding: '3px 8px',
    cursor: 'pointer',
    marginLeft: 'auto' as const,
  },
  legendToggle: {
    background: 'transparent',
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    color: TEXT_SECONDARY,
    fontSize: 10,
    padding: '3px 8px',
    cursor: 'pointer',
  },
  legendBox: {
    border: `1px dashed ${BORDER}`,
    borderRadius: 6,
    padding: '8px 10px',
    fontSize: 10,
    color: TEXT_SECONDARY,
    lineHeight: 1.7,
  },
  legendTerm: { color: TEXT_PRIMARY, fontWeight: 'bold' as const },
  paginationRow: {
    display: 'flex',
    alignItems: 'center' as const,
    gap: 8,
    marginTop: 6,
    fontSize: 10,
    color: TEXT_SECONDARY,
  },
  pageBtn: {
    background: INPUT_BG,
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    color: TEXT_PRIMARY,
    fontSize: 10,
    padding: '2px 8px',
    cursor: 'pointer',
  },
  pageBtnDisabled: { opacity: 0.4, cursor: 'not-allowed' as const },
  // spe-ui-explainers
  studySummary: { color: TEXT_SECONDARY, fontSize: 10, fontStyle: 'italic' as const, lineHeight: 1.5 },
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
            <th style={styles.th} title="N — tamaño de muestra: cantidad de eventos históricos evaluados para esta celda">
              N
            </th>
            <th style={styles.th} title="P̂ — frecuencia empírica observada (proporción histórica de veces que ocurrió el resultado)">
              P̂
            </th>
            <th
              style={styles.th}
              title="CI — intervalo de confianza Wilson 95%: rango donde probablemente cae la verdadera proporción dado el tamaño de muestra"
            >
              CI
            </th>
            <th
              style={styles.th}
              title="status — OK: suficientes datos, P̂ confiable. INSUFFICIENT_DATA: N por debajo del mínimo, nunca se fabrica un P̂. DEGRADED: calculado bajo salvedad de calidad de datos."
            >
              status
            </th>
            <th style={styles.th} title="Visualización compacta de P̂ con el whisker del CI Wilson 95%">
              gráfico
            </th>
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
              <td style={{ ...styles.td, minWidth: 110 }}>
                <ProbabilityCIBar
                  compact
                  pHat={c.p_hat}
                  ciLow={c.ci_low}
                  ciHigh={c.ci_high}
                  n={c.n}
                  status={c.status}
                  label={c.cell_key}
                />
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
  const [page, setPage] = useState(1)
  const [showLegend, setShowLegend] = useState(false)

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

  // JD FIX U5 — a stale `page` (N>1) used to survive into the FIRST
  // `useBookDetail` fetch for a newly-switched book (the old reset lived in
  // a `useEffect`, which only runs AFTER `useBookDetail`'s own effect has
  // already fired with the stale page — a wasted out-of-range GET). Reset
  // it synchronously, in the SAME render the book id changes (React's
  // documented "adjust state during render" pattern), so `useBookDetail`
  // below always sees the corrected page on its first fetch for this book.
  const [pageResetForBookId, setPageResetForBookId] = useState<string | null>(null)
  if (latestBookId !== pageResetForBookId) {
    setPageResetForBookId(latestBookId)
    if (page !== 1) setPage(1)
  }

  // JD FIX U6 — clear a stale `selectedCellKey` synchronously when
  // `effectiveStudyId` changes for ANY reason (not just the manual
  // family/study `onChange` handlers below, which already do this) —
  // otherwise an auto-fallback (family filter narrows / studies reload)
  // leaves `useCellDetail` fetching the OLD cell_key against the NEW study
  // -> a 404 until the user clicks a row again.
  const [cellResetForStudyId, setCellResetForStudyId] = useState<string>('')
  if (effectiveStudyId !== cellResetForStudyId) {
    setCellResetForStudyId(effectiveStudyId)
    if (selectedCellKey !== null) setSelectedCellKey(null)
  }

  const {
    book,
    cells,
    loading: bookLoading,
    error: bookError,
    refetch: refetchBook,
  } = useBookDetail(latestBookId, page, BOOK_PAGE_SIZE)
  const { cell: detailCell, loading: cellLoading, error: cellError } = useCellDetail(
    selectedCellKey ? effectiveStudyId : null,
    selectedCellKey,
  )

  const currentStudy = studies.find((s) => s.id === effectiveStudyId)
  const pagination = book?.pagination
  const totalCells = pagination?.total_cells ?? cells.length
  const pageSize = pagination?.page_size ?? BOOK_PAGE_SIZE
  const totalPages = Math.max(1, Math.ceil(totalCells / pageSize))
  const rangeStart = totalCells === 0 ? 0 : (page - 1) * pageSize + 1
  const rangeEnd = Math.min(page * pageSize, totalCells)

  // spe-dynamic-conditional-probabilities — split the book's mixed
  // base+conditional cells into two browsable groups (module docstring).
  const baseCells = useMemo(() => cells.filter((c) => !isConditionalCellKey(c.cell_key)), [cells])
  const conditionalCells = useMemo(() => cells.filter((c) => isConditionalCellKey(c.cell_key)), [cells])

  // spe-ui-upgrade FRONT 2 — Study F's unstratified month buckets, fed to
  // `CellDetail`'s `SeasonalBars` (`chartData.ts`). `[]` for every other
  // study (never fabricated) — `buildSeasonalBuckets` itself filters on
  // `filters.bucket_type === 'month'`, so this is a no-op unless the
  // current page's cells actually carry Study F's bucket shape.
  //
  // JD FIX U8 — pins the single outcome key Study F mines today
  // (`SEASONAL_OUTCOME_KEYS = ("hit_rate_positive",)`, specs_phase1.py) so
  // a future second seasonal outcome can't silently mix into this list.
  const seasonalMonthBuckets = useMemo(
    () => (effectiveStudyId === 'F' ? buildSeasonalBuckets(cells, 'month', 'hit_rate_positive') : []),
    [cells, effectiveStudyId],
  )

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
        <button
          type="button"
          style={styles.legendToggle}
          onClick={() => setShowLegend((v) => !v)}
          data-testid="study-explorer-legend-toggle"
        >
          ¿Qué es P̂/N/CI?
        </button>
        <button
          type="button"
          style={styles.refreshBtn}
          onClick={() => refetchBook()}
          data-testid="study-explorer-refresh"
        >
          ⟳ Actualizar
        </button>
      </div>

      {/* spe-ui-explainers — concise Spanish summary of the selected study,
          instead of relying solely on the raw English `description` in the
          dropdown above. `null` (nothing rendered) for a study not yet in
          `studySummaries.ts` — never a fabricated summary. */}
      {effectiveStudyId && studySummaryFor(effectiveStudyId) && (
        <div style={styles.studySummary} data-testid="study-explorer-study-summary">
          {studySummaryFor(effectiveStudyId)}
        </div>
      )}

      {/* spe-ui-explainers — collapsible help, hidden by default, ADDITIONAL
          to the focused "¿Qué es P̂/N/CI?" legend below. */}
      <HelpPanel testIdPrefix="study-explorer" />

      {showLegend && (
        <div style={styles.legendBox} data-testid="study-explorer-legend">
          <div>
            <span style={styles.legendTerm}>P̂</span> (frecuencia empírica): la proporción histórica de veces
            que el resultado ocurrió, calculada sobre los eventos que cumplieron los filtros de la celda.
          </div>
          <div>
            <span style={styles.legendTerm}>N</span> (tamaño de muestra): cuántos eventos históricos se
            evaluaron para esa celda. Cuanto más chico, menos confiable el P̂.
          </div>
          <div>
            <span style={styles.legendTerm}>CI</span> (intervalo de confianza, método{' '}
            <span style={styles.legendTerm}>wilson</span> al 95%): rango donde probablemente cae la
            verdadera proporción, dado N. Un CI ancho indica baja confianza pese a un P̂ concreto.
          </div>
          <div>
            <span style={styles.legendTerm}>OK</span>: suficientes datos, P̂ confiable. {' '}
            <span style={styles.legendTerm}>INSUFFICIENT_DATA</span>: N por debajo del mínimo requerido —
            nunca se fabrica un P̂. <span style={styles.legendTerm}>DEGRADED</span>: calculado bajo una
            salvedad de calidad de datos. <span style={styles.legendTerm}>STALE</span> (Scenario Board): el
            contexto en vivo está desactualizado o el WS se está reconectando.
          </div>
          <div>
            <span style={styles.legendTerm}>confirmado</span> (Scenario Board): la celda estratificada
            coincide con el bucket de volumen/delta en vivo actual; <span style={styles.legendTerm}>pendiente de confirmación</span>{' '}
            significa que aún no se comprobó ese estrato.
          </div>
        </div>
      )}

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
            <BookMeta book={book} onRefresh={refetchBook} />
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

                {/* spe-ui-upgrade — the API's `pagination` object used to be
                    ignored entirely (hardcoded page=1/size=200), so a book
                    with >200 cells truncated silently with no indication.
                    Paginates the WHOLE `book.cells` response (server splits
                    base+conditional together), never fabricates a total. */}
                {totalPages > 1 && (
                  <div style={styles.paginationRow} data-testid="study-explorer-pagination">
                    <button
                      type="button"
                      style={{ ...styles.pageBtn, ...(page <= 1 ? styles.pageBtnDisabled : undefined) }}
                      onClick={() => setPage((p) => Math.max(1, p - 1))}
                      disabled={page <= 1}
                    >
                      ← Anterior
                    </button>
                    <span data-testid="study-explorer-pagination-summary">
                      Mostrando {formatNumber(rangeStart, 0)}–{formatNumber(rangeEnd, 0)} de{' '}
                      {formatNumber(totalCells, 0)} celdas (página {page} de {totalPages})
                    </span>
                    <button
                      type="button"
                      style={{ ...styles.pageBtn, ...(page >= totalPages ? styles.pageBtnDisabled : undefined) }}
                      onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
                      disabled={page >= totalPages}
                    >
                      Siguiente →
                    </button>
                  </div>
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
            cells={baseCells}
            seasonalBuckets={seasonalMonthBuckets}
          />
        </div>
      )}
    </div>
  )
}
