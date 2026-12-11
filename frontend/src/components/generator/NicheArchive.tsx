import { useEffect, useState } from 'react'
import { TF_ROLE_COLORS } from '../../utils/colors'
import { formatNumber } from '../../utils/format'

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
  return <section aria-label="Mapa de nichos" className="gen-niche gen-quality-card">
    <strong>Mapa de nichos</strong>
    <div style={{ color: '#94a3b8', marginTop: 4 }}>aprox. (Cribado); no es aprobación ni ranking financiero.</div>
    {error ? <div role="status" className="gen-niche-note">{error}</div> : !data ? <div>Cargando…</div> : <>
      <div>Cobertura: {data.coverage_pct == null ? 'sin datos' : `${formatNumber(data.coverage_pct)}%`}</div>
      {data.cells.length === 0 ? <div className="gen-results-empty">Sin nichos registrados.</div> :
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 6, marginTop: 8 }}>
          {data.cells.map(cell => {
            const [family, horizon, thesis] = cell.niche
            const direction = cell.niche.length === 5 ? cell.niche[3] : 'Dirección desconocida'
            const exit = cell.niche[cell.niche.length - 1]
            const color = TF_ROLE_COLORS[ROLES[horizon]]?.text || '#94a3b8'
            const label = cell.representative ? 'Representante elegible' : cell.eligible ? 'Elegible' : 'Explorado'
            return <div key={cell.niche.join('|')} title={`${formatNumber(cell.trials, 0)} intentos · ${formatNumber(cell.eligible, 0)} elegibles`}
              style={{ background: cell.representative ? '#1e3a5f' : cell.eligible ? '#1e293b' : '#0d1117', border: '1px solid #334155', borderRadius: 4, padding: 6 }}>
              <div>{family} · <span style={{ color }}>{horizon}</span></div>
              <div>{thesis} · {direction} · {exit}</div>
              <div style={{ color: '#94a3b8' }}>{label} · {formatNumber(cell.trials, 0)} intentos · {formatNumber(cell.eligible, 0)} elegibles</div>
            </div>
          })}
        </div>}
    </>}
  </section>
}
