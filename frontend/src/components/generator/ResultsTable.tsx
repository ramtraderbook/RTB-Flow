import { useState, useEffect } from 'react'
import { orderMilestoneResults, useGeneratorStore } from '../../hooks/useGenerator'
import { formatNumber } from '../../utils/format'
import { fmtRatio, pfColor, isLiquidated } from '../../utils/metricFormat'
import { validateWithFreshReplay, failedReplayFilters } from '../../utils/freshReplayValidation'
import HelpPopover from './HelpPopover'
import { makerExecutionLabel } from './launch/ExecutionSection'
import { rejectionCount, MIN_NOTIONAL_USDT } from './minNotional'
import DetailPanel from './DetailPanel'
import CandidateDetailPanel from './CandidateDetailPanel'
import StrategyTradesPanel from './StrategyTradesPanel'
import './results/AutoResults.css'

// ── Utilidades de formato ─────────────────────────────────────────────────────
// Infinite-metric handling (fmtRatio / pfColor) and the LIQUIDATED reader
// (isLiquidated) live in ../../utils/metricFormat so every generator panel shares
// identical logic (FIX 1b/1c).

const fmt = (v: any, d = 2) => (v == null ? '—' : formatNumber(v, d))
const fmtPct = (v: any) => (v == null ? '—' : `${formatNumber(v, 1)}%`)

// ── Colores condicionales ─────────────────────────────────────────────────────

const wrColor = (v: any) => (v >= 55 ? 'var(--color-positive)' : v >= 45 ? 'var(--color-warning)' : 'var(--color-text)')
const fitnessColor = (v: any) => (v >= 0.6 ? 'var(--color-positive)' : v >= 0.4 ? 'var(--color-warning)' : 'var(--color-text)')
const dirColor = (d: any) => (d === 'LONG' ? 'var(--color-positive)' : d === 'SHORT' ? 'var(--color-text)' : 'var(--color-text-secondary)')
const ddColor = (v: any) => {
  const abs = Math.abs(v || 0)
  return abs < 5 ? 'var(--color-positive)' : abs < 10 ? 'var(--color-warning)' : 'var(--color-text)'
}

// ── Eval integrity ─────────────────────────────────────────────────────────────
// A SCREENING result whose cache eval was not clean (eval_errors / dropped_values)
// carries PARTIAL metrics: PF/WR/MaxDD/RET-DD/STAG are unreliable. The backend
// already de-ranks the row (fitness_score=0, passes_filters=0) and records a
// `eval_not_clean(...)` entry in filter_failures. Detect it so the UI can flag the
// headline metrics instead of showing partial numbers as if they were trustworthy.

const parseFailures = (raw: any): any[] => {
  if (Array.isArray(raw)) return raw
  if (typeof raw === 'string' && raw) {
    try {
      const parsed = JSON.parse(raw)
      return Array.isArray(parsed) ? parsed : []
    } catch {
      return []
    }
  }
  return []
}

const isEvalNotClean = (s: any) =>
  parseFailures(s?.filter_failures).some(
    (f: any) => typeof f === 'string' && f.startsWith('eval_not_clean'),
  )

// Style + render wrapper for a metric cell whose value is unreliable (partial eval).
const partialCellStyle = { color: 'var(--color-text-muted)', textDecoration: 'line-through', opacity: 0.7 }
const PARTIAL_TITLE =
  'Eval no limpia (eval_errors/dropped_values): métricas PARCIALES, no confiables. ' +
  'La fila ya está de-rankeada (fitness 0). Re-evaluar con un Replay Nautilus fresco.'

// FIX B2: SCREENING (Cribado / cache) rows carry APPROXIMATE PnL/WR — exits are
// decided at 5m bar close, not tick-by-tick. Their metric cells must NOT look as
// trustworthy as a VALIDATED Replay Nautilus run. Mute (grey, no strikethrough —
// the numbers are approximate, not dropped) their PF/WR/DD/net cells so the
// semantic colors don't read as full-confidence. The SCREENING badge/tooltip stay.
const screeningCellStyle = { color: 'var(--color-text-muted)', opacity: 1 }
const SCREENING_METRIC_TITLE =
  'SCREENING (Cribado/cache): PnL/WR APROXIMADOS (exits a cierre de vela 5m, no tick). ' +
  'Números de-enfatizados a propósito — confirmar con un Replay Nautilus fresco.'
// A SCREENING result (or any cache-backed row) → approximate metrics.
const isScreening = (s: any) =>
  s?.result_class === 'SCREENING' || s?.used_cache === true || s?.used_cache === 1

// ── Columnas ──────────────────────────────────────────────────────────────────

const COLUMNS = [
  { key: 'rank',                  label: '#',          sortable: false, width: 28 },
  { key: 'strategy_name',         label: 'NOMBRE',     sortable: true,  width: 180 },
  { key: 'direction',             label: 'DIR',        sortable: true,  width: 44 },
  { key: 'profit_factor',         label: 'PF',  sortable: true,  width: 52 },
  { key: 'win_rate',              label: 'WR%', sortable: true,  width: 56 },
  { key: 'max_drawdown_pct',      label: 'MaxDD%',     sortable: true,  width: 64 },
  { key: 'total_trades',          label: 'TRADES',     sortable: true,  width: 56 },
  { key: 'ret_dd_ratio',          label: 'RET/DD',     sortable: true,  width: 60 },
  { key: 'stagnation_pct',        label: 'STAG%',      sortable: true,  width: 56 },
  { key: 'fitness_score',         label: 'FITNESS',    sortable: true,  width: 64 },
  { key: 'replay_verdict',        label: 'Veredicto',  sortable: false, width: 100 },
  { key: 'replay_pf',             label: 'PF',         sortable: false, width: 60 },
  { key: 'replay_wr',             label: 'WR%',        sortable: false, width: 56 },
  { key: 'replay_dd',             label: 'MaxDD%',     sortable: false, width: 64 },
  { key: 'replay_trades',         label: 'TRADES',      sortable: false, width: 56 },
  { key: 'replay_ret',            label: 'RET/DD',     sortable: false, width: 60 },
  { key: 'replay_stag',           label: 'STAG%',      sortable: false, width: 56 },
  { key: 'replay_fitness',        label: 'FITNESS',    sortable: false, width: 64 },
  { key: 'actions',               label: '',           sortable: false, width: 130 },
]

// ── Estilos ───────────────────────────────────────────────────────────────────

const S: Record<string, any> = {
  wrap: {
    border: '1px solid var(--color-border-row)',
    borderRadius: 10,
    padding: '12px 14px',
    fontFamily: 'monospace',
    fontSize: 12,
    color: 'var(--color-text)',
  },
  header: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 },
  title: { fontWeight: 'bold', color: 'var(--color-text)', fontSize: 13 },
  table: { width: '100%', borderCollapse: 'collapse', fontSize: 11 },
  td: {
    padding: '4px 6px',
    borderBottom: '1px solid var(--color-panel-alt)',
    verticalAlign: 'middle',
    whiteSpace: 'nowrap',
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    maxWidth: 200,
  },
  trHover: (hover, expanded) => ({
    background: expanded ? 'var(--color-surface-3)' : hover ? 'var(--color-surface-3)' : 'transparent',
    cursor: 'pointer',
    transition: 'background 0.1s',
  }),
  badge: (color) => ({
    padding: '1px 5px',
    borderRadius: 3,
    background: 'var(--color-panel-alt)',
    color,
    fontWeight: 'bold',
    fontSize: 11,
  }),
  btn: (color) => ({
    background: 'transparent',
    border: '1px solid var(--color-border-strong)',
    borderRadius: 3,
    color,
    padding: '1px 6px',
    fontFamily: 'monospace',
    fontSize: 11,
    cursor: 'pointer',
    marginRight: 3,
    whiteSpace: 'nowrap',
  }),
  emptyMsg: {
    textAlign: 'center',
    color: 'var(--color-text-muted)',
    padding: '32px 0',
    fontSize: 12,
  },
  toggleRow: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
    marginBottom: 6,
    fontSize: 11,
    color: 'var(--color-text-muted)',
  },
  expandedRow: {
    background: 'var(--color-panel-alt)',
    padding: '10px 12px',
    borderBottom: '1px solid var(--color-border-row)',
    fontSize: 11,
  },
}

// ── Componente principal ──────────────────────────────────────────────────────

export default function ResultsTable() {
  const {
    results,
    allResults,
    status,
    loading,
    sortKey,
    sortDir,
    expandedId,
    showAllResults,
    runType,
    runHistory,
    selectedRunId,
    setSort,
    setExpanded,
    setShowAllResults,
    saveStrategy,
    downloadYaml,
    loadRun,
  } = useGeneratorStore()

  const isManual = runType === 'manual'
  const makerExecution = runType === 'auto' ? makerExecutionLabel(runHistory?.find(run => run.run_id === selectedRunId)?.execution) : null

  const [hoverRow, setHoverRow] = useState(null)
  const [savingId, setSavingId] = useState(null)
  const [confirmSaveId, setConfirmSaveId] = useState(null)

  // Trades panel modal
  const [candidateDetailId, setCandidateDetailId] = useState<any>(null)
  const [tradesPanel, setTradesPanel] = useState(null) // { id, name }

  // Detail panel state
  const [detailData, setDetailData] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)

  // PR3: promotion state (SCREENING fresh replay trigger)
  const [promotingId, setPromotingId] = useState(null)
  const [promotionPhase, setPromotionPhase] = useState('')
  // Batch top-N validation state
  const [topN, setTopN] = useState(3)
  const [batchValidating, setBatchValidating] = useState(false)
  const [batchProgress, setBatchProgress] = useState(null) // { done, total, current }

  // ── Datos a mostrar ────────────────────────────────────────────────────

  const rawData = showAllResults ? allResults : results

  useEffect(() => {
    let current = true
    if (expandedId == null) {
      setDetailData(null)
      setDetailLoading(false)
      return
    }
    const row = rawData.find((s, idx) => (s.id ?? idx) === expandedId)
    const stratId = row?.id
    if (!stratId) {
      setDetailData(null)
      setDetailLoading(false)
      return
    }
    setDetailLoading(true)
    setDetailData(null)
    fetch(`/api/generator/strategies/${stratId}`)
      .then((r) => r.ok ? r.json() : null)
      .then((data) => {
        if (current) { setDetailData(data?.id === stratId ? data : null); setDetailLoading(false) }
      })
      .catch(() => { if (current) setDetailLoading(false) })
    return () => { current = false }
  }, [expandedId, rawData])

  // Ordenar
  const sorted = runType === 'milestone' ? orderMilestoneResults(rawData) : [...rawData].sort((a, b) => {
    const va = a[sortKey] ?? 0
    const vb = b[sortKey] ?? 0
    if (typeof va === 'string') return sortDir === 'asc' ? va.localeCompare(vb) : vb.localeCompare(va)
    return sortDir === 'asc' ? va - vb : vb - va
  })

  // SCREENING rows in the current view — drives the batch top-N validation control.
  const screeningCount = sorted.filter((s) => s && s.result_class === 'SCREENING').length

  const hasResults = sorted.length > 0
  const isRunning = status === 'generating' || status === 'backtesting'

  const saveBlocked = (s: any) => {
    if (!s) return true
    let fitness = s.fitness_json
    if (typeof fitness === 'string') { try { fitness = JSON.parse(fitness) } catch { fitness = null } }
    let detailFitness = detailData?.id === s.id && expandedId === s.id ? detailData.fitness_json : null
    if (typeof detailFitness === 'string') { try { detailFitness = JSON.parse(detailFitness) } catch { detailFitness = null } }
    const detailApproval = detailData?.id === s.id && expandedId === s.id ? detailData.replay_approval : null
    return savingId === s.id || (fitness?.replay_approval ?? s.replay_approval)?.verdict === 'REJECTED' || (detailFitness?.replay_approval ?? detailApproval)?.verdict === 'REJECTED' || promotingId != null || batchValidating
  }

  // ── Handlers ────────────────────────────────────────────────────────────

  const handleSave = async (strategy) => {
    if (saveBlocked(strategy)) return
    if (confirmSaveId === strategy.id) {
      setSavingId(strategy.id)
      setConfirmSaveId(null)
      await saveStrategy(strategy.id, strategy.strategy_name)
      setSavingId(null)
    } else {
      setConfirmSaveId(strategy.id)
      setTimeout(() => setConfirmSaveId((id) => id === strategy.id ? null : id), 3000)
    }
  }

  // PR3: Fresh replay promotion from SCREENING row (Generator UI)
  // Reuses the canonical nautilus backtest launch (/api/nautilus/backtest/run with cache_mode=none)
  // + records lineage via the generator promote mark (injects promoted_to into fitness_json).
  // The fresh run (execution_mode=nautilus_trade_fill, no cache) is the path to result_class=VALIDATED.
  // Core promotion logic: launches the fresh Replay Nautilus, polls to completion,
  // records lineage via the promote gate. Returns the fresh run_id and the
  // operator-filter verdict (replay_approval) on success;
  // THROWS on any failure. No UI side effects (no alert / no setPromotingId) so it
  // can be reused both per-row (handlePromoteFresh) and in batch (handleValidateTopN).
  const promoteFreshCore = async (strategy) => {
    if (!strategy || strategy.result_class !== 'SCREENING') {
      throw new Error('La estrategia no es SCREENING (ya validada o motor Legacy)')
    }
    if (!selectedRunId) {
      throw new Error('No active run context for promotion (load a run first)')
    }
    // Single shared implementation (also used by the LLM panel). It waits for the
    // full-window replay without the old ~6 minute cap and returns the operator-
    // filter verdict the promote gate computed on the Replay metrics.
    const { freshRunId, replayApproval } = await validateWithFreshReplay({
      strategyId: strategy.id,
      runId: selectedRunId,
      onPhase: (phase) => { setPromotionPhase(phase); setPromotingId(strategy.id) },
    })
    return { freshRunId, replayApproval }
  }

  // Per-row promote: wraps the core with the row's UX (spinner + alert + reload).
  const handlePromoteFresh = async (strategy) => {
    if (!strategy || strategy.result_class !== 'SCREENING') return
    if (!selectedRunId) {

      alert('No active run context for promotion (load a run first)')
      return
    }
    setPromotingId(strategy.id)
    try {
      const { freshRunId, replayApproval } = await promoteFreshCore(strategy)
      const verdictLine = !replayApproval
        ? ''
        : replayApproval.verdict === 'APPROVED'
          ? '\n\nAPROBADA: cumple tus filtros en el Replay completo.'
          : `\n\nRECHAZADA por tus filtros en el Replay completo: ${failedReplayFilters(replayApproval).join(', ') || 'sin detalle'}.`

      alert(`Promoted: strategy validated by fresh Replay Nautilus (run ${freshRunId}) and lineage recorded.\nReload run to see VALIDATED.${verdictLine}`)
      if (loadRun && selectedRunId) {
        await loadRun(selectedRunId)
      }
    } catch (e) {

      alert(`Promotion failed: ${e.message || e}`)
    } finally {
      setPromotingId(null)
    }
  }

  // Batch: validate the top-N SCREENING rows in the CURRENT sort order, SEQUENTIALLY.
  // Sequential by design — each fresh replay is a heavy Nautilus subprocess; running
  // them in parallel would contend for resources. Reuses promoteFreshCore per item so
  // the per-row and batch paths share the exact same gate-compliant logic. Failures are
  // collected (not fatal) so one bad strategy does not abort the rest.
  const handleValidateTopN = async () => {
    const candidates = sorted
      .filter((s) => s && s.result_class === 'SCREENING')
      .slice(0, topN)
    if (candidates.length === 0) {

      alert('No hay estrategias SCREENING para validar en la vista actual.')
      return
    }
    if (!selectedRunId) {

      alert('No active run context for promotion (load a run first)')
      return
    }
    setBatchValidating(true)
    let okCount = 0
    let approvedCount = 0
    let rejectedCount = 0
    const failures = []
    for (let i = 0; i < candidates.length; i++) {
      const s = candidates[i]
      setBatchProgress({ done: i, total: candidates.length, current: s.strategy_name })
      setPromotingId(s.id)
      try {
        const { replayApproval } = await promoteFreshCore(s)
        okCount += 1
        if (replayApproval?.verdict === 'APPROVED') approvedCount += 1
        if (replayApproval?.verdict === 'REJECTED') rejectedCount += 1
      } catch (e) {
        failures.push(`${s.strategy_name}: ${e.message || e}`)
      }
    }
    setPromotingId(null)
    setBatchProgress(null)
    setBatchValidating(false)
    if (loadRun && selectedRunId) {
      await loadRun(selectedRunId)
    }

    alert(
      `Validación batch: ${okCount}/${candidates.length} validadas con Replay Nautilus fresco.`
      + (approvedCount + rejectedCount > 0
        ? `\nFiltros sobre el Replay completo: ${approvedCount} aprobadas, ${rejectedCount} rechazadas.`
        : '')
      + (failures.length ? `\n\nNo validadas:\n${failures.join('\n')}` : '')
    )
  }

  // ── Render ───────────────────────────────────────────────────────────────

  return (
    <div className={`auto-results-workspace ${runType === 'auto' ? 'has-preview' : ''}`}>
    <div className="bg-panel auto-results-master" style={S.wrap}>
      <div style={S.header}>
        <div style={S.title}>
          Estrategias
          {makerExecution && <small> · {makerExecution} · Cribado: solo señales</small>}
          {isManual ? (
            // Manual: mostrar total evaluadas, sin distinción passed/failed
            allResults.length > 0 && (
              <span style={{ color: 'var(--color-text-secondary)', fontWeight: 'normal', marginLeft: 8, fontSize: 11 }}>
                {allResults.length} evaluada{allResults.length !== 1 ? 's' : ''}
              </span>
            )
          ) : (
            <>
              {results.length > 0 && (
                <span style={{ color: 'var(--color-positive)', fontWeight: 'normal', marginLeft: 8, fontSize: 11 }}>
                  {results.length} pasaron
                </span>
              )}
              {allResults.length > results.length && (
                <span style={{ color: 'var(--color-text-muted)', fontWeight: 'normal', marginLeft: 6, fontSize: 11 }}>
                  / {allResults.length} total
                </span>
              )}
            </>
          )}
        </div>

        {/* Toggle passed/all — solo en modo auto/llm */}
        {!isManual && allResults.length > 0 && (
          <div style={S.toggleRow}>
            <label style={{ cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 4 }}>
              <input
                type="checkbox"
                style={{ accentColor: 'var(--color-text-muted)', cursor: 'pointer' }}
                checked={showAllResults}
                onChange={(e) => setShowAllResults(e.target.checked)}
              />
              Ver todas ({allResults.length})
            </label>
          </div>
        )}
      </div>

      {/* Batch top-N validation: validate the best SCREENING candidates (current sort
          order) with fresh Replay Nautilus, sequentially. Only shown when there are
          SCREENING rows and a run is loaded. */}
      {runType !== 'milestone' && selectedRunId && screeningCount > 0 && (
        <div
          data-testid="batch-validate-row"
          style={{
            display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap',
            padding: '6px 10px', marginBottom: 8, background: 'var(--color-panel-alt)',
            border: '1px solid var(--color-border)', borderRadius: 6,
          }}
          title="Valida los candidatos SCREENING en el orden actual de la tabla con un Replay Nautilus fresco, uno por uno. Completar Replay no implica aprobación ni rentabilidad."
        >
          <span style={{ color: 'var(--color-warning)', fontSize: 11, fontWeight: 'bold' }}>
            VALIDAR TOP
          </span>
          <input
            type="number"
            aria-label="Número de finalistas"
            min={1}
            max={screeningCount}
            value={topN}
            disabled={batchValidating}
            onChange={(e) => setTopN(Math.max(1, Math.min(screeningCount, Number(e.target.value) || 1)))}
            style={{
              width: 48, background: 'var(--color-surface-3)', color: 'var(--color-text)',
              border: '1px solid var(--color-border-strong)', borderRadius: 4, padding: '2px 4px', fontSize: 12,
            }}
          />
          <span className="text-fg-dim" style={{ fontSize: 11 }}>
            de {screeningCount} SCREENING · orden actual de la tabla · Replay fresco secuencial
          </span>
          <button
            type="button"
            onClick={handleValidateTopN}
            disabled={batchValidating}
            style={{
              background: batchValidating ? 'var(--color-surface-3)' : 'var(--color-primary)',
              color: batchValidating ? 'var(--color-text-secondary)' : 'var(--color-text)',
              border: 'none', borderRadius: 4, padding: '3px 10px',
              fontSize: 11, fontWeight: 'bold',
              cursor: batchValidating ? 'default' : 'pointer',
            }}
          >
            {batchValidating && batchProgress
              ? `Validating ${batchProgress.done + 1}/${batchProgress.total}: ${batchProgress.current}…`
              : 'Validate finalists'}
          </button>
        </div>
      )}

      {/* Tabla */}
      {!hasResults && !loading && (
        <div style={S.emptyMsg}>
          {isRunning
            ? 'Esperando resultados...'
            : status === 'idle'
            ? 'Configura y ejecuta el generador para ver estrategias'
            : isManual
            ? 'El backtest no produjo resultados — revisá el YAML y el rango de fechas'
            : 'Ninguna estrategia paso los filtros — prueba relajar los criterios'}
          {!isManual && status === 'completed' && results.length === 0 && allResults.length > 0 && (
            <div style={{ marginTop: 6, fontSize: 11 }}>
              Hay {allResults.length} estrategia(s) con 0 trades o que no cumplieron los filtros.
              <br />
              Activa "Ver todas" para inspeccionarlas.
            </div>
          )}
        </div>
      )}

      {hasResults && (
        <div className="gen-strategy-scroll" style={{ overflowX: 'auto' }}>
          <p className="gen-strategy-note"><span>aprox. (Cribado) · solo SCREENING</span><HelpPopover label="Ayuda: Métricas aproximadas">aprox. (Cribado) solo para filas SCREENING; confirmar con Replay Nautilus fresco</HelpPopover> · confirmar con Replay fresco</p>
          <table className="gen-strategy-table gen-results-table auto-results-grid" style={S.table}>
            <thead>
              <tr className="auto-results-groups"><th colSpan={3}>Estrategia</th><th colSpan={7}>Cribado aprox.</th><th colSpan={8}>{sorted.some(s => !isScreening(s) && s.result_class !== 'VALIDATED') ? 'Replay Nautilus / otros resultados' : 'Replay Nautilus'}</th><th>Acciones</th></tr>
              <tr>
                {COLUMNS.map((col) => (
                  <th
                    key={col.key}
                    className={col.key === 'strategy_name' ? 'gen-results-sticky-identity' : col.key === 'actions' ? 'gen-results-sticky-actions' : undefined}
                    style={{ width: col.width }}
                    aria-sort={col.sortable ? (sortKey === col.key ? (sortDir === 'asc' ? 'ascending' : 'descending') : 'none') : undefined}
                  >
                    {col.sortable ? <button type="button" className="gen-strategy-sort" onClick={() => setSort(col.key)}>
                      {col.label}{sortKey === col.key && <span aria-hidden="true"> {sortDir === 'desc' ? '▼' : '▲'}</span>}
                    </button> : col.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sorted.map((s, idx) => {
                const showCandidate = runType === 'milestone' && s.id != null && candidateDetailId === s.id
                const isExpanded = expandedId === (s.id ?? idx)
                const rowId = s.id ?? idx
                const noTrades = runType === 'auto' && (s.total_trades == null || s.total_trades === 0)
                const partialEval = isEvalNotClean(s)
                const screeningMuted = !partialEval && isScreening(s)
                let fitness: any = s.fitness_json
                if (typeof fitness === 'string') { try { fitness = JSON.parse(fitness) } catch { fitness = null } }
                const screeningEvidence = fitness?.screening_evidence
                const signalsOnly = screeningEvidence?.execution_ignored === 'maker'
                const screeningMetricTitle = signalsOnly ? 'No medido: Cribado solo señales' : 'sin trades'
                const approval = fitness?.replay_approval ?? s.replay_approval
                const verdict = approval?.verdict === 'REJECTED' ? 'RECHAZADA' : approval?.verdict === 'APPROVED' ? 'APROBADA' : '—'
                const reasons = failedReplayFilters(approval).join(' · ')
                // FIX B2: pick a metric cell's style — partial-eval (dropped, red/
                // strikethrough) wins, then SCREENING (approximate, grey muted),
                // else the full-saturation semantic color.
                const metricCell = (semanticColor: string) =>
                  partialEval
                    ? { ...S.td, ...partialCellStyle }
                    : screeningMuted
                    ? { ...S.td, ...screeningCellStyle }
                    : { ...S.td, color: semanticColor }
                const metricTitle = partialEval
                  ? PARTIAL_TITLE
                  : screeningMuted
                  ? SCREENING_METRIC_TITLE
                  : undefined
                return [
                  <tr
                    key={`row-${rowId}`}
                    tabIndex={0}
                    onKeyDown={(e) => {
                      if (e.target !== e.currentTarget) return
                      if (e.key === 'Enter' || e.key === ' ') {
                        e.preventDefault()
                        setExpanded(rowId)
                      } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
                        e.preventDefault()
                        const nextIndex = idx + (e.key === 'ArrowDown' ? 1 : -1)
                        const next = sorted[nextIndex]
                        if (!next) return
                        setExpanded(next.id ?? nextIndex)
                        const rows = e.currentTarget.parentElement?.querySelectorAll('tr[data-result-row]')
                        ;(rows?.[nextIndex] as HTMLElement | undefined)?.focus()
                      }
                    }}
                    data-result-row="true"
                    className={isExpanded ? 'auto-results-selected' : undefined}
                    style={S.trHover(hoverRow === rowId, isExpanded)}
                    onMouseEnter={() => setHoverRow(rowId)}
                    onMouseLeave={() => setHoverRow(null)}
                    onClick={() => setExpanded(rowId)}
                  >
                    {/* Rank */}
                    <td style={{ ...S.td, color: 'var(--color-text-muted)', textAlign: 'center' }}>
                      {idx + 1}
                    </td>

                    {/* Nombre */}
                    <td className="gen-results-sticky-identity" style={{ ...S.td, maxWidth: 180 }}>
                      <span title={s.strategy_name} style={{
                        color: s.passes_filters === 1 ? 'var(--color-text)' : 'var(--color-text-muted)',
                        display: 'block',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}>
                        {s.strategy_name || '—'}
                      </span>
                      {signalsOnly && <small>{screeningEvidence.entry_signal_count?.toLocaleString('es-AR') ?? '—'} señales · ejecución ignorada</small>}
                      {runType === 'auto' && (rejectionCount(s) ?? 0) > 0 && <span style={{ display: 'block', color: 'var(--color-warning)', whiteSpace: 'normal' }}>{rejectionCount(s)?.toLocaleString('es-AR')} entradas rechazadas por mínimo de {MIN_NOTIONAL_USDT} USDT</span>}
                      {s.result_class === 'SCREENING' && (
                        <span
                          style={{
                            display: 'inline-block',
                            padding: '0px 4px',
                            borderRadius: 2,
                            background: 'var(--color-panel-alt)',
                            border: '1px solid var(--color-border-strong)',
                            color: 'var(--color-warning)',
                            fontSize: 11,
                            fontWeight: 'bold',
                            whiteSpace: 'nowrap',
                            marginTop: 2,
                            letterSpacing: '0.04em',
                          }}
                          title="Nautilus screening result — requires fresh replay to confirm edge before promoting"
                        >
                          SCREENING
                        </span>
                      )}
                      {partialEval && (
                        <span
                          style={{
                            display: 'inline-block',
                            padding: '0px 4px',
                            borderRadius: 2,
                            background: 'var(--color-panel-alt)',
                            border: '1px solid var(--color-border-strong)',
                            color: 'var(--color-text)',
                            fontSize: 11,
                            fontWeight: 'bold',
                            whiteSpace: 'nowrap',
                            marginTop: 2,
                            marginLeft: 4,
                            letterSpacing: '0.04em',
                          }}
                          title={PARTIAL_TITLE}
                        >
                          PARTIAL
                        </span>
                      )}
                      {isLiquidated(s) && (
                        <span
                          style={{
                            display: 'inline-block',
                            padding: '0px 4px',
                            borderRadius: 2,
                            background: 'var(--color-panel-alt)',
                            border: '1px solid var(--color-negative)',
                            color: 'var(--color-text)',
                            fontSize: 11,
                            fontWeight: 'bold',
                            whiteSpace: 'nowrap',
                            marginTop: 2,
                            marginLeft: 4,
                            letterSpacing: '0.04em',
                          }}
                          title="Cuenta LIQUIDADA durante el backtest (equity a cero / floored). Un wipeout NO es un simple mal drawdown — la estrategia reventó la cuenta."
                        >
                          💀 LIQUIDATED
                        </span>
                      )}
                    </td>

                    {/* Dirección */}
                    <td style={S.td}>
                      <span style={S.badge(dirColor(s.direction))}>
                        {s.direction?.slice(0, 1) || '?'}
                      </span>
                    </td>

                    {/* PF, WR and drawdown are undefined without trades. */}
                    <td style={metricCell(pfColor(s.profit_factor))} title={isScreening(s) && noTrades ? screeningMetricTitle : metricTitle}>
                      {isScreening(s) && !noTrades ? fmtRatio(s.profit_factor) : '—'}
                    </td>
                    <td style={metricCell(wrColor(s.win_rate))} title={isScreening(s) && noTrades ? screeningMetricTitle : metricTitle}>
                      {isScreening(s) && !noTrades ? fmtPct(s.win_rate) : '—'}
                    </td>
                    <td style={metricCell(ddColor(s.max_drawdown_pct))} title={isScreening(s) && noTrades ? screeningMetricTitle : metricTitle}>
                      {isScreening(s) && !noTrades ? fmtPct(s.max_drawdown_pct) : '—'}
                    </td>

                    {/* Trades */}
                    <td style={{ ...S.td, color: (s.total_trades || 0) >= 30 ? 'var(--color-text)' : 'var(--color-warning)' }}>
                      {isScreening(s) ? (s.total_trades ?? '—') : '—'}
                    </td>

                    {/* Ret/DD */}
                    <td style={metricCell((s.ret_dd_ratio || 0) > 0 ? 'var(--color-text-secondary)' : 'var(--color-text-muted)')} title={isScreening(s) && noTrades ? screeningMetricTitle : metricTitle}>
                      {isScreening(s) && !noTrades ? `${s.ret_dd_ratio > 0 ? '+' : ''}${fmt(s.ret_dd_ratio)}` : '—'}
                    </td>

                    {/* Stag% */}
                    <td style={metricCell((s.stagnation_pct || 0) < 30 ? 'var(--color-text)' : 'var(--color-warning)')} title={isScreening(s) && noTrades ? screeningMetricTitle : metricTitle}>
                      {isScreening(s) && !noTrades ? fmtPct(s.stagnation_pct) : '—'}
                    </td>

                    {/* Fitness */}
                    <td style={{ ...S.td, color: fitnessColor(s.fitness_score), fontWeight: 'bold' }}>
                      {isScreening(s) ? fmt(s.fitness_score, 3) : '—'}
                    </td>

                    <td style={S.td} title={reasons || 'Sin detalle de filtros'}>{verdict}</td>
                    <td style={metricCell(pfColor(s.profit_factor))} title={!isScreening(s) && noTrades ? 'sin trades' : undefined}>{!isScreening(s) && !noTrades ? fmtRatio(s.profit_factor) : '—'}</td>
                    <td style={metricCell(wrColor(s.win_rate))} title={!isScreening(s) && noTrades ? 'sin trades' : undefined}>{!isScreening(s) && !noTrades ? fmtPct(s.win_rate) : '—'}</td>
                    <td style={metricCell(ddColor(s.max_drawdown_pct))} title={!isScreening(s) && noTrades ? 'sin trades' : undefined}>{!isScreening(s) && !noTrades ? fmtPct(s.max_drawdown_pct) : '—'}</td>
                    <td style={S.td}>{!isScreening(s) ? (s.total_trades ?? '—') : '—'}</td>
                    <td style={S.td} title={!isScreening(s) && noTrades ? 'sin trades' : undefined}>{!isScreening(s) && !noTrades ? `${s.ret_dd_ratio > 0 ? '+' : ''}${fmt(s.ret_dd_ratio)}` : '—'}</td>
                    <td style={S.td} title={!isScreening(s) && noTrades ? 'sin trades' : undefined}>{!isScreening(s) && !noTrades ? fmtPct(s.stagnation_pct) : '—'}</td>
                    <td style={S.td}>{!isScreening(s) ? fmt(s.fitness_score, 3) : '—'}</td>
                    {/* Acciones */}
                    <td className="auto-results-actions gen-results-sticky-actions" style={{ ...S.td, width: 130 }} onClick={(e) => e.stopPropagation()}>
                      <button
                        style={S.btn('var(--color-text-muted)')}
                        onClick={() => setExpanded(rowId)}
                        title="Ver detalle"
                      >
                        {isExpanded ? 'Close' : 'View'}
                      </button>
                      <button
                        style={S.btn('var(--color-text-secondary)')}
                        onClick={() => downloadYaml(s.id, s.strategy_name)}
                        title="Descargar YAML"
                      >
                        YAML
                      </button>
                       {runType !== 'milestone' && <button
                         style={S.btn(
                           confirmSaveId === s.id ? 'var(--color-warning)'
                           : savingId === s.id ? 'var(--color-text-muted)'
                           : 'var(--color-positive)'
                         )}
                         onClick={() => handleSave(s)}
                         disabled={saveBlocked(s)}
                         title={approval?.verdict === 'REJECTED' ? 'Replay rechazado: no se puede guardar' : promotingId != null || batchValidating ? 'Replay en curso: no se puede guardar' : 'Guardar en produccion' }
                       >
                         {savingId === s.id ? '...'
                           : confirmSaveId === s.id ? 'Confirm'
                           : 'Save'}
                       </button>}
                       {runType === 'milestone' && s.id != null && (
                         <button
                           style={S.btn('var(--color-positive)')}
                           aria-label={`Detalle de ${s.strategy_name}`}
                           aria-expanded={candidateDetailId === s.id}
                           onClick={() => setCandidateDetailId(candidateDetailId === s.id ? null : s.id)}
                           title="Detalle de la candidata: Replay completo (aprobación) y Guardar con los gates del servidor"
                         >
                           Detalle
                         </button>
                       )}
                       <button
                         style={S.btn('var(--color-text-secondary)')}
                         onClick={() => setTradesPanel({ id: s.id, name: s.strategy_name })}
                         title="Ver operaciones cerradas"
                       >
                         Trades
                       </button>
                       {runType !== 'milestone' && s.result_class === 'SCREENING' && (
                         <button
                           style={S.btn(promotingId === s.id ? 'var(--color-text-muted)' : 'var(--color-text-secondary)')}
                           onClick={(e) => { e.stopPropagation(); handlePromoteFresh(s) }}
                           disabled={promotingId === s.id}
                           title="Launch fresh Nautilus replay (no cache) for this SCREENING result. This is the required step to VALIDATED (per promotion ladder). Reuses nautilus /run machinery."
                         >
                           {promotingId === s.id ? (promotionPhase === 'gates' ? 'Verificando fidelidad…' : '...') : 'Validate fresh'}
                         </button>
                       )}
                    </td>
                  </tr>,

                  isExpanded && runType !== 'auto' && (
                    <tr key={`exp-${rowId}`}>
                      <td colSpan={COLUMNS.length} style={{ padding: '4px 0 8px 0', border: 'none' }}>
                        {detailLoading && (
                          <div style={{ color: 'var(--color-text-muted)', fontFamily: 'monospace', fontSize: 11, padding: '16px 0', textAlign: 'center' }}>
                            Cargando detalle...
                          </div>
                        )}
                        {!detailLoading && detailData && (
                          <DetailPanel
                            strategy={detailData}
                            onClose={() => setExpanded(rowId)}
                            initialCapital={500}
                          />
                        )}
                        {!detailLoading && !detailData && (
                          <div style={{ color: 'var(--color-text)', fontFamily: 'monospace', fontSize: 11, padding: '8px 0' }}>
                            Error al cargar el detalle
                          </div>
                        )}
                      </td>
                    </tr>
                  ),

                  // Milestone candidates: full-window Replay approval + Save (S14, JD-A-101).
                  showCandidate && (
                    <tr key={`cand-${rowId}`}>
                      <td colSpan={COLUMNS.length} style={{ padding: '4px 0 8px 0', border: 'none' }}>
                        <CandidateDetailPanel strategyId={s.id} expectedRunId={selectedRunId} />
                      </td>
                    </tr>
                  ),
                ]
              })}
            </tbody>
          </table>
        </div>
      )}

    </div>
    {runType === 'auto' && <aside className="auto-results-preview" aria-label="Vista previa de estrategia">
      <h2>Vista previa de estrategia</h2>
      {expandedId == null ? <p>Seleccioná una estrategia para ver su detalle.</p> : detailLoading ? <p>Cargando detalle...</p> : detailData?.id === expandedId ? <DetailPanel auto key={expandedId} strategy={detailData} onClose={() => setExpanded(expandedId)} initialCapital={500} saveBlocked={saveBlocked(rawData.find((s, idx) => (s.id ?? idx) === expandedId))} /> : <p>Error al cargar el detalle</p>}
    </aside>}
      {/* Modal: Operaciones cerradas por estrategia */}
      {tradesPanel && (
        <div
          style={{
            position: 'fixed',
            inset: 0,
            zIndex: 100,
            background: 'rgba(0,0,0,0.75)',
            display: 'flex',
            alignItems: 'flex-start',
            justifyContent: 'center',
            padding: '24px 16px',
            overflowY: 'auto',
          }}
          onClick={(e) => { if (e.target === e.currentTarget) setTradesPanel(null) }}
        >
          <div style={{ width: '100%', maxWidth: 1100 }}>
            <StrategyTradesPanel
              strategyId={tradesPanel.id}
              strategyName={tradesPanel.name}
              onClose={() => setTradesPanel(null)}
            />
          </div>
        </div>
      )}
    </div>
  )
}
