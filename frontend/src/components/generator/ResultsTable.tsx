import { useState, useEffect, useRef } from 'react'
import { orderMilestoneResults, useGeneratorStore } from '../../hooks/useGenerator'
import { formatNumber } from '../../utils/format'
import { fmtRatio, pfColor, isLiquidated } from '../../utils/metricFormat'
import DetailPanel from './DetailPanel'
import StrategyTradesPanel from './StrategyTradesPanel'

// ── Utilidades de formato ─────────────────────────────────────────────────────
// Infinite-metric handling (fmtRatio / pfColor) and the LIQUIDATED reader
// (isLiquidated) live in ../../utils/metricFormat so every generator panel shares
// identical logic (FIX 1b/1c).

const fmt = (v: any, d = 2) => (v == null ? '—' : formatNumber(v, d))
const fmtPct = (v: any) => (v == null ? '—' : `${formatNumber(v, 1)}%`)

// ── Colores condicionales ─────────────────────────────────────────────────────

const wrColor = (v: any) => (v >= 55 ? '#4ade80' : v >= 45 ? '#fbbf24' : '#f87171')
const fitnessColor = (v: any) => (v >= 0.6 ? '#4ade80' : v >= 0.4 ? '#fbbf24' : '#f87171')
const dirColor = (d: any) => (d === 'LONG' ? '#4ade80' : d === 'SHORT' ? '#f87171' : '#93c5fd')
const ddColor = (v: any) => {
  const abs = Math.abs(v || 0)
  return abs < 5 ? '#4ade80' : abs < 10 ? '#fbbf24' : '#f87171'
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
const partialCellStyle = { color: '#6b7280', textDecoration: 'line-through', opacity: 0.7 }
const PARTIAL_TITLE =
  'Eval no limpia (eval_errors/dropped_values): métricas PARCIALES, no confiables. ' +
  'La fila ya está de-rankeada (fitness 0). Re-evaluar con un Replay Nautilus fresco.'

// FIX B2: SCREENING (Cribado / cache) rows carry APPROXIMATE PnL/WR — exits are
// decided at 5m bar close, not tick-by-tick. Their metric cells must NOT look as
// trustworthy as a VALIDATED Replay Nautilus run. Mute (grey, no strikethrough —
// the numbers are approximate, not dropped) their PF/WR/DD/net cells so the
// semantic colors don't read as full-confidence. The SCREENING badge/tooltip stay.
const screeningCellStyle = { color: '#9ca3af', opacity: 0.65 }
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
  { key: 'profit_factor',         label: 'PF',         sortable: true,  width: 52 },
  { key: 'win_rate',              label: 'WR%',        sortable: true,  width: 56 },
  { key: 'max_drawdown_pct',      label: 'MaxDD%',     sortable: true,  width: 64 },
  { key: 'total_trades',          label: 'TRADES',     sortable: true,  width: 56 },
  { key: 'ret_dd_ratio',          label: 'RET/DD',     sortable: true,  width: 60 },
  { key: 'stagnation_pct',        label: 'STAG%',      sortable: true,  width: 56 },
  { key: 'fitness_score',         label: 'FITNESS',    sortable: true,  width: 64 },
  { key: 'actions',               label: 'ACCIONES',   sortable: false, width: 130 },
]

// ── Estilos ───────────────────────────────────────────────────────────────────

const S: Record<string, any> = {
  wrap: {
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: '12px 14px',
    fontFamily: 'monospace',
    fontSize: 12,
    color: '#e5e7eb',
  },
  header: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 },
  title: { fontWeight: 'bold', color: '#f9fafb', fontSize: 13 },
  table: { width: '100%', borderCollapse: 'collapse', fontSize: 11 },
  th: (sortable, active) => ({
    color: active ? '#93c5fd' : '#6b7280',
    padding: '4px 6px',
    textAlign: 'left',
    borderBottom: '1px solid #1f2937',
    cursor: sortable ? 'pointer' : 'default',
    userSelect: 'none',
    fontWeight: active ? 'bold' : 'normal',
    whiteSpace: 'nowrap',
  }),
  td: {
    padding: '4px 6px',
    borderBottom: '1px solid #0f172a',
    verticalAlign: 'middle',
    whiteSpace: 'nowrap',
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    maxWidth: 200,
  },
  trHover: (hover, expanded) => ({
    background: expanded ? '#1e293b' : hover ? '#161f2e' : 'transparent',
    cursor: 'pointer',
    transition: 'background 0.1s',
  }),
  badge: (color) => ({
    padding: '1px 5px',
    borderRadius: 3,
    background: `${color}22`,
    color,
    fontWeight: 'bold',
    fontSize: 10,
  }),
  btn: (color) => ({
    background: 'transparent',
    border: `1px solid ${color}44`,
    borderRadius: 3,
    color,
    padding: '1px 6px',
    fontFamily: 'monospace',
    fontSize: 10,
    cursor: 'pointer',
    marginRight: 3,
    whiteSpace: 'nowrap',
  }),
  emptyMsg: {
    textAlign: 'center',
    color: '#4b5563',
    padding: '32px 0',
    fontSize: 12,
  },
  toggleRow: {
    display: 'flex',
    alignItems: 'center',
    gap: 8,
    marginBottom: 6,
    fontSize: 11,
    color: '#6b7280',
  },
  expandedRow: {
    background: '#0f172a',
    padding: '10px 12px',
    borderBottom: '1px solid #1f2937',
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
    selectedRunId,
    setSort,
    setExpanded,
    setShowAllResults,
    saveStrategy,
    downloadYaml,
    loadRun,
  } = useGeneratorStore()

  const isManual = runType === 'manual'

  const [hoverRow, setHoverRow] = useState(null)
  const [savingId, setSavingId] = useState(null)
  const [confirmSaveId, setConfirmSaveId] = useState(null)

  // Trades panel modal
  const [tradesPanel, setTradesPanel] = useState(null) // { id, name }

  // Detail panel state
  const [detailData, setDetailData] = useState(null)
  const [detailLoading, setDetailLoading] = useState(false)
  const prevExpandedId = useRef(null)

  // PR3: promotion state (SCREENING fresh replay trigger)
  const [promotingId, setPromotingId] = useState(null)
  // Batch top-N validation state
  const [topN, setTopN] = useState(3)
  const [batchValidating, setBatchValidating] = useState(false)
  const [batchProgress, setBatchProgress] = useState(null) // { done, total, current }

  // ── Datos a mostrar ────────────────────────────────────────────────────

  const rawData = showAllResults ? allResults : results

  useEffect(() => {
    // Solo fetch cuando cambia el expandedId a un nuevo valor
    if (expandedId == null) {
      setDetailData(null)
      prevExpandedId.current = null
      return
    }
    if (expandedId === prevExpandedId.current) return
    prevExpandedId.current = expandedId

    // Buscar el strategy_id real en los datos
    const row = rawData.find((s, idx) => (s.id ?? idx) === expandedId)
    const stratId = row?.id
    if (!stratId) {
      setDetailData(null)
      return
    }

    setDetailLoading(true)
    setDetailData(null)
    fetch(`/api/generator/strategies/${stratId}`)
      .then((r) => r.ok ? r.json() : null)
      .then((data) => {
        setDetailData(data)
        setDetailLoading(false)
      })
      .catch(() => setDetailLoading(false))
  }, [expandedId])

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

  // ── Handlers ────────────────────────────────────────────────────────────

  const handleSave = async (strategy) => {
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
  // records lineage via the promote gate. Returns the fresh run_id on success;
  // THROWS on any failure. No UI side effects (no alert / no setPromotingId) so it
  // can be reused both per-row (handlePromoteFresh) and in batch (handleValidateTopN).
  const promoteFreshCore = async (strategy) => {
    if (!strategy || strategy.result_class !== 'SCREENING') {
      throw new Error('La estrategia no es SCREENING (ya validada o motor Legacy)')
    }
    if (!selectedRunId) {
      throw new Error('No active run context for promotion (load a run first)')
    }
    {
      // 1. Fetch run meta for dates/capital (generator_runs has direct cols + config_json)
      const runResp = await fetch(`/api/generator/runs/${selectedRunId}`)
      const run = runResp.ok ? await runResp.json() : {}
      // The fresh replay MUST cover the same window the strategy was screened on, or the
      // server window gate (PROMOTION_WINDOW_MISMATCH) rejects it. Fail loudly instead of
      // silently defaulting to an arbitrary window that validates the wrong period.
      const dateFrom = run.date_from
      const dateTo = run.date_to
      if (!dateFrom || !dateTo) {
        throw new Error('Run has no date window; cannot launch a faithful fresh replay')
      }
      const capital = run.initial_capital != null ? run.initial_capital : 500
      const lev = run.leverage != null ? run.leverage : 5

      // 2. Fetch full strat detail for yaml_content (list rows are light)
      const detailResp = await fetch(`/api/generator/strategies/${strategy.id}`)
      const detail = detailResp.ok ? await detailResp.json() : {}
      const yamlContent = detail.yaml_content || ''

      if (!yamlContent) {
        throw new Error('No yaml_content for strategy; cannot launch inline fresh replay')
      }

      // 3. Launch fresh (reuse nautilus machinery; force no-cache for VALIDATED path)
      const freshBody = {
        yaml_content: yamlContent,
        date_from: dateFrom,
        date_to: dateTo,
        capital,
        leverage: lev,
        slippage_pct: 0.01,
        fees_pct: 0.055,
        execution_mode: 'nautilus_trade_fill',
        planner_mode: 'warn',
        cache_mode: 'none',
      }
      const launchResp = await fetch('/api/nautilus/backtest/run', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(freshBody),
      })
      const launchData = launchResp.ok ? await launchResp.json() : {}
      if (!launchResp.ok) {
        throw new Error((launchData.detail && (launchData.detail.message || JSON.stringify(launchData.detail))) || 'Nautilus fresh launch failed')
      }
      const freshRunId = launchData.run_id || launchData.id
      if (!freshRunId) {
        throw new Error('Fresh launch returned no run_id')
      }

      // 4. Poll the fresh run to completion BEFORE promoting. The promote gate requires
      //    status=done + VALIDATED; calling it while the run is still 'running' always
      //    422s. Poll status every 3s up to ~6min, then promote. (Previous bug: promoted
      //    immediately and swallowed the 422 → no promotion was ever recorded.)
      setPromotingId(strategy.id)
      const POLL_MS = 3000
      const MAX_POLLS = 120 // ~6 minutes
      let finalStatus = null
      for (let i = 0; i < MAX_POLLS; i++) {
        let st: any = {}
        try {
          const stResp = await fetch(`/api/nautilus/backtest/runs/${freshRunId}/status`)
          st = stResp.ok ? await stResp.json() : {}
        } catch {
          st = {} // transient fetch error — fall through to the inter-poll wait
        }
        if (st.status === 'done') { finalStatus = 'done'; break }
        if (st.status === 'error') {
          throw new Error(`Fresh replay failed: ${st.error_msg || 'unknown error'}`)
        }
        await new Promise((r) => setTimeout(r, POLL_MS))
      }
      if (finalStatus !== 'done') {
        throw new Error(`Fresh replay did not finish in time (run ${freshRunId} still running). Reload the run and retry promotion once it completes.`)
      }

      // 5. Run finished — record lineage. Surface a 422 from the gate instead of
      //    swallowing it, so a non-VALIDATED / mismatched run is visible to the user.
      const promoteResp = await fetch(`/api/generator/strategies/${strategy.id}/promote`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ nautilus_run_id: freshRunId }),
      })
      if (!promoteResp.ok) {
        const errData = await promoteResp.json().catch(() => ({}))
        const msg = (errData.detail && (errData.detail.message || JSON.stringify(errData.detail))) || `Promotion rejected (HTTP ${promoteResp.status})`
        throw new Error(msg)
      }

      return freshRunId
    }
  }

  // Per-row promote: wraps the core with the row's UX (spinner + alert + reload).
  const handlePromoteFresh = async (strategy) => {
    if (!strategy || strategy.result_class !== 'SCREENING') return
    if (!selectedRunId) {
      // eslint-disable-next-line no-alert
      alert('No active run context for promotion (load a run first)')
      return
    }
    setPromotingId(strategy.id)
    try {
      const freshRunId = await promoteFreshCore(strategy)
      // eslint-disable-next-line no-alert
      alert(`Promoted: strategy validated by fresh Replay Nautilus (run ${freshRunId}) and lineage recorded.\nReload run to see VALIDATED.`)
      if (loadRun && selectedRunId) {
        await loadRun(selectedRunId)
      }
    } catch (e) {
      // eslint-disable-next-line no-alert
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
      // eslint-disable-next-line no-alert
      alert('No hay estrategias SCREENING para validar en la vista actual.')
      return
    }
    if (!selectedRunId) {
      // eslint-disable-next-line no-alert
      alert('No active run context for promotion (load a run first)')
      return
    }
    setBatchValidating(true)
    let okCount = 0
    const failures = []
    for (let i = 0; i < candidates.length; i++) {
      const s = candidates[i]
      setBatchProgress({ done: i, total: candidates.length, current: s.strategy_name })
      setPromotingId(s.id)
      try {
        await promoteFreshCore(s)
        okCount += 1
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
    // eslint-disable-next-line no-alert
    alert(
      `Validación batch: ${okCount}/${candidates.length} validadas con Replay Nautilus fresco.`
      + (failures.length ? `\n\nNo validadas:\n${failures.join('\n')}` : '')
    )
  }

  // ── Render ───────────────────────────────────────────────────────────────

  return (
    <div className="bg-panel" style={S.wrap}>
      <div style={S.header}>
        <div style={S.title}>
          Estrategias
          {isManual ? (
            // Manual: mostrar total evaluadas, sin distinción passed/failed
            allResults.length > 0 && (
              <span style={{ color: '#93c5fd', fontWeight: 'normal', marginLeft: 8, fontSize: 11 }}>
                {allResults.length} evaluada{allResults.length !== 1 ? 's' : ''}
              </span>
            )
          ) : (
            <>
              {results.length > 0 && (
                <span style={{ color: '#4ade80', fontWeight: 'normal', marginLeft: 8, fontSize: 11 }}>
                  {results.length} pasaron
                </span>
              )}
              {allResults.length > results.length && (
                <span style={{ color: '#6b7280', fontWeight: 'normal', marginLeft: 6, fontSize: 11 }}>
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
                style={{ accentColor: '#6b7280', cursor: 'pointer' }}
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
            padding: '6px 10px', marginBottom: 8, background: '#0f172a',
            border: '1px solid #f59e0b', borderRadius: 6,
          }}
          title="Valida los N mejores candidatos SCREENING (orden actual de la tabla) con un Replay Nautilus fresco, uno por uno. SCREENING = PnL aproximado; el Replay confirma el edge real."
        >
          <span style={{ color: '#fbbf24', fontSize: 11, fontWeight: 'bold' }}>
            VALIDAR TOP
          </span>
          <input
            type="number"
            min={1}
            max={screeningCount}
            value={topN}
            disabled={batchValidating}
            onChange={(e) => setTopN(Math.max(1, Math.min(screeningCount, Number(e.target.value) || 1)))}
            style={{
              width: 48, background: '#1e293b', color: '#e2e8f0',
              border: '1px solid #475569', borderRadius: 4, padding: '2px 4px', fontSize: 12,
            }}
          />
          <span className="text-fg-dim" style={{ fontSize: 11 }}>
            de {screeningCount} SCREENING · con Replay Nautilus fresco
          </span>
          <button
            type="button"
            onClick={handleValidateTopN}
            disabled={batchValidating}
            style={{
              background: batchValidating ? '#334155' : '#f59e0b',
              color: batchValidating ? '#94a3b8' : '#0f172a',
              border: 'none', borderRadius: 4, padding: '3px 10px',
              fontSize: 11, fontWeight: 'bold',
              cursor: batchValidating ? 'default' : 'pointer',
            }}
          >
            {batchValidating && batchProgress
              ? `Validando ${batchProgress.done + 1}/${batchProgress.total}: ${batchProgress.current}…`
              : 'Validar finalistas'}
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
        <div style={{ overflowX: 'auto' }}>
          <table style={S.table}>
            <thead>
              <tr>
                {COLUMNS.map((col) => (
                  <th
                    key={col.key}
                    style={{ ...S.th(col.sortable, sortKey === col.key), width: col.width }}
                    onClick={() => col.sortable && setSort(col.key)}
                  >
                    {col.label}
                    {col.sortable && sortKey === col.key && (
                      <span style={{ marginLeft: 3, fontSize: 9 }}>
                        {sortDir === 'desc' ? '▼' : '▲'}
                      </span>
                    )}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sorted.map((s, idx) => {
                const isExpanded = expandedId === (s.id ?? idx)
                const rowId = s.id ?? idx
                const partialEval = isEvalNotClean(s)
                const screeningMuted = !partialEval && isScreening(s)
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
                    style={S.trHover(hoverRow === rowId, isExpanded)}
                    onMouseEnter={() => setHoverRow(rowId)}
                    onMouseLeave={() => setHoverRow(null)}
                    onClick={() => setExpanded(rowId)}
                  >
                    {/* Rank */}
                    <td style={{ ...S.td, color: '#4b5563', textAlign: 'center' }}>
                      {idx + 1}
                    </td>

                    {/* Nombre */}
                    <td style={{ ...S.td, maxWidth: 180 }}>
                      <span title={s.strategy_name} style={{
                        color: s.passes_filters === 1 ? '#e5e7eb' : '#6b7280',
                        display: 'block',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}>
                        {s.strategy_name || '—'}
                      </span>
                      {s.result_class === 'SCREENING' && (
                        <span
                          style={{
                            display: 'inline-block',
                            padding: '0px 4px',
                            borderRadius: 2,
                            background: '#78350f44',
                            border: '1px solid #f59e0b88',
                            color: '#fbbf24',
                            fontSize: 9,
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
                            background: '#7f1d1d44',
                            border: '1px solid #ef444488',
                            color: '#f87171',
                            fontSize: 9,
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
                            background: '#450a0a',
                            border: '1px solid #ef4444',
                            color: '#fca5a5',
                            fontSize: 9,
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

                    {/* PF */}
                    <td style={metricCell(pfColor(s.profit_factor))} title={metricTitle}>
                      {fmtRatio(s.profit_factor)}
                    </td>

                    {/* WR% */}
                    <td style={metricCell(wrColor(s.win_rate))} title={metricTitle}>
                      {fmtPct(s.win_rate)}
                    </td>

                    {/* MaxDD% */}
                    <td style={metricCell(ddColor(s.max_drawdown_pct))} title={metricTitle}>
                      {fmt(s.max_drawdown_pct, 1)}%
                    </td>

                    {/* Trades */}
                    <td style={{ ...S.td, color: (s.total_trades || 0) >= 30 ? '#e5e7eb' : '#fbbf24' }}>
                      {s.total_trades ?? '—'}
                    </td>

                    {/* Ret/DD */}
                    <td style={metricCell((s.ret_dd_ratio || 0) > 0 ? '#93c5fd' : '#6b7280')} title={metricTitle}>
                      {fmt(s.ret_dd_ratio)}
                    </td>

                    {/* Stag% */}
                    <td style={metricCell((s.stagnation_pct || 0) < 30 ? '#e5e7eb' : '#fbbf24')} title={metricTitle}>
                      {fmtPct(s.stagnation_pct)}
                    </td>

                    {/* Fitness */}
                    <td style={{ ...S.td, color: fitnessColor(s.fitness_score), fontWeight: 'bold' }}>
                      {fmt(s.fitness_score, 3)}
                    </td>

                    {/* Acciones */}
                    <td style={{ ...S.td, width: 130 }} onClick={(e) => e.stopPropagation()}>
                      <button
                        style={S.btn('#6b7280')}
                        onClick={() => setExpanded(rowId)}
                        title="Ver detalle"
                      >
                        {isExpanded ? 'Cerrar' : 'Ver'}
                      </button>
                      <button
                        style={S.btn('#93c5fd')}
                        onClick={() => downloadYaml(s.id, s.strategy_name)}
                        title="Descargar YAML"
                      >
                        YAML
                      </button>
                       {runType !== 'milestone' && <button
                         style={S.btn(
                           confirmSaveId === s.id ? '#fbbf24'
                           : savingId === s.id ? '#6b7280'
                           : '#4ade80'
                         )}
                         onClick={() => handleSave(s)}
                         disabled={savingId === s.id}
                         title="Guardar en produccion"
                       >
                         {savingId === s.id ? '...'
                           : confirmSaveId === s.id ? 'Confirmar'
                           : 'Save'}
                       </button>}
                       <button
                         style={S.btn('#a78bfa')}
                         onClick={() => setTradesPanel({ id: s.id, name: s.strategy_name })}
                         title="Ver operaciones cerradas"
                       >
                         Trades
                       </button>
                       {runType !== 'milestone' && s.result_class === 'SCREENING' && (
                         <button
                           style={S.btn(promotingId === s.id ? '#6b7280' : '#22d3ee')}
                           onClick={(e) => { e.stopPropagation(); handlePromoteFresh(s) }}
                           disabled={promotingId === s.id}
                           title="Launch fresh Nautilus replay (no cache) for this SCREENING result. This is the required step to VALIDATED (per promotion ladder). Reuses nautilus /run machinery."
                         >
                           {promotingId === s.id ? '...' : 'Validate fresh'}
                         </button>
                       )}
                    </td>
                  </tr>,

                  isExpanded && (
                    <tr key={`exp-${rowId}`}>
                      <td colSpan={COLUMNS.length} style={{ padding: '4px 0 8px 0', border: 'none' }}>
                        {detailLoading && (
                          <div style={{ color: '#4b5563', fontFamily: 'monospace', fontSize: 11, padding: '16px 0', textAlign: 'center' }}>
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
                          <div style={{ color: '#f87171', fontFamily: 'monospace', fontSize: 11, padding: '8px 0' }}>
                            Error al cargar el detalle
                          </div>
                        )}
                      </td>
                    </tr>
                  ),
                ]
              })}
            </tbody>
          </table>
        </div>
      )}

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
