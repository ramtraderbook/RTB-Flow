import { useEffect, useState } from 'react'
import { TF_ROLE_COLORS } from '../../utils/colors'
import { formatNumber } from '../../utils/format'
type Cell = { niche: string[]; trials: number; eligible: number; representative: { iteration: number; strategy_id: number } | null }
type Archive = { cells: Cell[]; coverage_pct: number | null; niche_universe_size?: number | null }
const READABLE = '#c4cce4'
const ROLES: Record<string, string> = { scalping: 'Scalping', intraday: 'Intradía', intraday_long: 'Intradía-L', macro_context: 'Contexto/IA', macro: 'Macro/IA' }

export default function NicheArchive({ runId, lane }: { runId: string; lane?: 'milestone' | 'classic' }) {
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
        if (active && token === sequence && !(error instanceof DOMException && error.name === 'AbortError')) {
          setState({ runId, error: error instanceof Error && error.message === 'Invalid archive' ? 'No se pudo cargar el mapa de nichos.' : 'Mapa de nichos no disponible (la API no respondió)' })
        }
      }
    }
    // No competir con el primer fetch del carril: un desmontaje inmediato cancela esta carga.
    const start = window.setTimeout(() => { void load() }, 0)
    const timer = window.setInterval(load, 10000)
    return () => { active = false; controller.abort(); window.clearTimeout(start); window.clearInterval(timer) }
  }, [runId])
  const data = state.runId === runId ? state.data : undefined
  const error = state.runId === runId ? state.error : undefined
  const knownLane = lane === 'milestone' ? 'milestone' : lane === 'classic' ? 'clásico' : null
  const coverageText = (archive: Archive) => {
    const universe = archive.niche_universe_size
    const recorded = archive.cells.length
    if (archive.coverage_pct == null) return 'Sin cobertura de nichos registrada. No es un cero: esta corrida no tiene archivo de cobertura.'
    const pct = `${formatNumber(archive.coverage_pct)}%`
    const confirmed = Number.isInteger(universe) && (universe as number) > 0 && recorded <= (universe as number)
      && Math.abs(archive.coverage_pct - (100 * recorded / (universe as number))) < 0.05
    if (confirmed) return `Cobertura: ${pct} · ${formatNumber(recorded, 0)} de ${formatNumber(universe as number, 0)} combinaciones registradas`
    if (Number.isInteger(universe) && (universe as number) > 0) return `Cobertura informada: ${pct}. El universo archivado (${formatNumber(universe as number, 0)}) no confirma esa fracción; no se muestra un denominador inventado.`
    return `Cobertura: ${pct}`
  }
  return <section aria-label="Mapa de nichos" className="gen-niche gen-quality-card">
    <strong>Mapa de nichos</strong>
    {knownLane && <div>Carril {knownLane}.</div>}
    <div style={{ color: READABLE, marginTop: 4, fontSize: 13 }}>aprox. (Cribado); no es aprobación ni ranking financiero.</div>
    {error ? <div role="status" className="gen-niche-note">{error}</div> : !data ? <div>Cargando…</div> : <>
      <div>{coverageText(data)}</div>
      {data.cells.length === 0 ? (data.coverage_pct == null ? null : <div className="gen-results-empty">Sin nichos registrados.</div>) :
        <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 6, marginTop: 8 }}>
          {data.cells.map(cell => {
            const [family, horizon, thesis] = cell.niche
            const rawDirection = cell.niche.length === 5 ? cell.niche[3] : 'Dirección desconocida'
            const direction = rawDirection === 'LONG' ? 'Largo' : rawDirection === 'SHORT' ? 'Corto' : rawDirection
            const exit = cell.niche[cell.niche.length - 1]
            const color = TF_ROLE_COLORS[ROLES[horizon]]?.text || READABLE
            const label = cell.representative ? 'Representante elegible' : cell.eligible ? 'Elegible' : 'Explorado'
            return <div key={cell.niche.join('|')} title={`${formatNumber(cell.trials, 0)} intentos · ${formatNumber(cell.eligible, 0)} elegibles`}
              style={{ background: cell.representative ? '#1e3a5f' : cell.eligible ? '#1e293b' : '#0d1117', border: '1px solid #334155', borderRadius: 4, padding: 6, fontSize: 13 }}>
              <div>{family} · <span style={{ color }}>{ROLES[horizon] || horizon}</span></div>
              <div>{thesis} · {direction} · {exit}</div>
              <div style={{ color: READABLE, fontSize: 13 }}>{label} · {formatNumber(cell.trials, 0)} intentos · {formatNumber(cell.eligible, 0)} elegibles</div>
            </div>
          })}
        </div>}
    </>}
  </section>
}
