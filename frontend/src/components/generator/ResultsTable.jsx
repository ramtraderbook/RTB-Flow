import { useState, useEffect, useRef } from 'react'
import { useGeneratorStore } from '../../hooks/useGenerator'
import { formatNumber } from '../../utils/format'
import DetailPanel from './DetailPanel'
import StrategyTradesPanel from './StrategyTradesPanel'

// ── Utilidades de formato ─────────────────────────────────────────────────────

const fmt = (v, d = 2) => (v == null ? '—' : formatNumber(v, d))
const fmtPct = (v) => (v == null ? '—' : `${formatNumber(v, 1)}%`)
const fmtSign = (v, d = 2) => {
  if (v == null) return '—'
  const s = v >= 0 ? '+' : ''
  return `${s}${formatNumber(v, d)}`
}

// ── Colores condicionales ─────────────────────────────────────────────────────

const pfColor = (v) => (v >= 1.5 ? '#4ade80' : v >= 1.0 ? '#fbbf24' : '#f87171')
const wrColor = (v) => (v >= 55 ? '#4ade80' : v >= 45 ? '#fbbf24' : '#f87171')
const fitnessColor = (v) => (v >= 0.6 ? '#4ade80' : v >= 0.4 ? '#fbbf24' : '#f87171')
const dirColor = (d) => (d === 'LONG' ? '#4ade80' : d === 'SHORT' ? '#f87171' : '#93c5fd')
const ddColor = (v) => {
  const abs = Math.abs(v || 0)
  return abs < 5 ? '#4ade80' : abs < 10 ? '#fbbf24' : '#f87171'
}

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

const S = {
  wrap: {
    background: '#111827',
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
    setSort,
    setExpanded,
    setShowAllResults,
    saveStrategy,
    downloadYaml,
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
  const sorted = [...rawData].sort((a, b) => {
    const va = a[sortKey] ?? 0
    const vb = b[sortKey] ?? 0
    if (typeof va === 'string') return sortDir === 'asc' ? va.localeCompare(vb) : vb.localeCompare(va)
    return sortDir === 'asc' ? va - vb : vb - va
  })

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

  // ── Render ───────────────────────────────────────────────────────────────

  return (
    <div style={S.wrap}>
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
                    </td>

                    {/* Dirección */}
                    <td style={S.td}>
                      <span style={S.badge(dirColor(s.direction))}>
                        {s.direction?.slice(0, 1) || '?'}
                      </span>
                    </td>

                    {/* PF */}
                    <td style={{ ...S.td, color: pfColor(s.profit_factor) }}>
                      {fmt(s.profit_factor)}
                    </td>

                    {/* WR% */}
                    <td style={{ ...S.td, color: wrColor(s.win_rate) }}>
                      {fmtPct(s.win_rate)}
                    </td>

                    {/* MaxDD% */}
                    <td style={{ ...S.td, color: ddColor(s.max_drawdown_pct) }}>
                      {fmt(s.max_drawdown_pct, 1)}%
                    </td>

                    {/* Trades */}
                    <td style={{ ...S.td, color: (s.total_trades || 0) >= 30 ? '#e5e7eb' : '#fbbf24' }}>
                      {s.total_trades ?? '—'}
                    </td>

                    {/* Ret/DD */}
                    <td style={{ ...S.td, color: (s.ret_dd_ratio || 0) > 0 ? '#93c5fd' : '#6b7280' }}>
                      {fmt(s.ret_dd_ratio)}
                    </td>

                    {/* Stag% */}
                    <td style={{ ...S.td, color: (s.stagnation_pct || 0) < 30 ? '#e5e7eb' : '#fbbf24' }}>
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
                       <button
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
                       </button>
                       <button
                         style={S.btn('#a78bfa')}
                         onClick={() => setTradesPanel({ id: s.id, name: s.strategy_name })}
                         title="Ver operaciones cerradas"
                       >
                         Trades
                       </button>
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
