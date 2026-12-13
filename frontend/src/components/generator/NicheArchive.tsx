import { useEffect, useState } from 'react'
import { TF_ROLE_COLORS } from '../../utils/colors'
import { formatNumber } from '../../utils/format'
import './LLMQualityPanel.css'

type Cell = { niche: string[]; trials: number; eligible: number; representative: { iteration: number; strategy_id: number } | null }
type Archive = { cells: Cell[]; coverage_pct: number | null }
const ROLES: Record<string, string> = { scalping: 'Scalping', intraday: 'Intradía', intraday_long: 'Intradía-L', macro_context: 'Contexto/IA', macro: 'Macro/IA' }

export default function NicheArchive({ runId }: { runId: string }) {
  const [state, setState] = useState<{ runId: string; data?: Archive; error?: string }>({ runId })
  useEffect(() => {
    let active = true
    let sequence = 0
    const controller = new AbortController()
    const load = async () => {
      const token = ++sequence
      try {
        const response = await fetch(`/api/generator/llm/runs/${encodeURIComponent(runId)}/archive`, { signal: controller.signal })
        if (!response.ok) throw new Error(`HTTP ${response.status}`)
        const data = await response.json()
        if (!data || !Array.isArray(data.cells) || data.cells.some((cell: any) =>
          !cell || !Array.isArray(cell.niche) || ![4, 5].includes(cell.niche.length) || !cell.niche.every((value: unknown) => typeof value === 'string') ||
          !Number.isInteger(cell.trials) || !Number.isInteger(cell.eligible))) throw new Error('Invalid archive')
        if (active && token === sequence) setState({ runId, data })
      } catch (error) {
        if (active && token === sequence) setState({ runId, error: error instanceof Error && error.message === 'Invalid archive' ? 'No se pudo cargar el mapa de nichos.' : 'Mapa de nichos no disponible (la API no respondió)' })
      }
    }
    void load()
    const timer = setInterval(load, 10000)
    return () => { active = false; controller.abort(); clearInterval(timer) }
  }, [runId])
  const data = state.runId === runId ? state.data : undefined
  const error = state.runId === runId ? state.error : undefined
  const rows = [...new Set((data?.cells ?? []).map(cell => JSON.stringify([cell.niche[0], cell.niche[2], cell.niche[cell.niche.length - 1]])))]
  const columns = [...new Set((data?.cells ?? []).map(cell => JSON.stringify([cell.niche[1], cell.niche.length === 5 ? cell.niche[3] : 'Dirección desconocida'])))]
  const registered = new Set((data?.cells ?? []).map(cell => JSON.stringify(cell.niche))).size
  const total = rows.length * columns.length
  return <section aria-label="Mapa de nichos" className="gen-niche gen-quality-card neural-niche">
    <strong>Mapa de nichos</strong>
    <div style={{ color: 'var(--color-text-secondary)', marginTop: 4 }}>aprox. (Cribado); no es aprobación ni ranking financiero.</div>
    {error ? <div role="status" className="gen-niche-note">{error}</div> : !data ? <div>Cargando…</div> : <>
      <div>Cobertura del backend: {data.coverage_pct == null ? 'Sin datos · requiere backend' : `${formatNumber(data.coverage_pct, 1)}%`}</div>
      {data.cells.length === 0 ? <div className="gen-results-empty">Sin nichos registrados.</div> : <>
        <div>Cobertura: {formatNumber(registered / total * 100, 1)}% · {formatNumber(registered, 0)} de {formatNumber(total, 0)} combinaciones registradas</div>
        <div className="neural-niche-scroll" tabIndex={0} role="region" aria-label="Mapa de nichos"><table className="neural-niche-table"><thead><tr><th>Familia / tesis / salida</th>{columns.map(column => { const [horizon, direction] = JSON.parse(column); return <th key={column} scope="col"><span style={{ color: TF_ROLE_COLORS[ROLES[horizon]]?.text || 'var(--color-text-secondary)' }}>{ROLES[horizon] || horizon}</span><br />{direction}</th> })}</tr></thead><tbody>
          {rows.map(row => { const [family, thesis, exit] = JSON.parse(row); return <tr key={row}><th scope="row">{family}<br />{thesis} · {exit}</th>{columns.map(column => { const [horizon, direction] = JSON.parse(column); const cell = data.cells.find(item => item.niche[0] === family && item.niche[2] === thesis && item.niche[item.niche.length - 1] === exit && item.niche[1] === horizon && (item.niche.length === 5 ? item.niche[3] : 'Dirección desconocida') === direction); const label = cell?.representative ? 'Representante elegible' : cell?.eligible ? 'Elegible' : 'Explorado'; return <td key={column}>{cell ? <div title={`${formatNumber(cell.trials, 0)} intentos · ${formatNumber(cell.eligible, 0)} elegibles`}><strong>{cell.representative ? '◆' : cell.eligible ? '●' : '○'} {formatNumber(cell.trials, 0)}</strong><br />{label} · {formatNumber(cell.eligible, 0)} elegibles</div> : <>—<br />Sin registro</>}</td> })}</tr> })}
        </tbody></table></div>
      </>}
    </>}
  </section>
}
