import { useEffect, useState, type ReactNode } from 'react'
import { fetchIndexPage, isApiError, type ApiError, type IndexPage, type IndexQuery,
  type ExecutionIndex, type ResultIndex } from './campaignApi'
import ApiErrorBanner from './ApiErrorBanner'

type Row = ExecutionIndex | ResultIndex
// Labels only: transitions and approval are exclusively backend-owned.
const states = ['IDEA', 'GENERATED', 'STATIC_VALIDATED', 'SMOKE_PASSED', 'SEMANTIC_VERIFIED',
  'MINTED', 'CRIBADO_PASSED', 'REPLAY_PASSED', 'WFO_PASSED', 'TRUE_WFO_PASSED', 'SENSITIVITY_PASSED',
  'MONTE_CARLO_PASSED', 'SCENARIOS_PASSED', 'LATENCY_PASSED', 'OOS_PASSED', 'APPROVED_FOR_PAPER',
  'PAPER_PASSED', 'TESTNET_PASSED', 'APPROVED_FOR_REAL', 'CANDIDATE_REJECTED']

export default function CampaignPagedIndex({ view, children, externalRevision = 0, onDirtyChange, headingControl }: {
  view: 'executions' | 'results'; children: (rows: Row[]) => ReactNode; externalRevision?: number; onDirtyChange?: (dirty: boolean) => void; headingControl?: ReactNode
}) {
  const [query, setQuery] = useState<IndexQuery>({ page: 1, page_size: 25, q: '', state: '', sort: 'newest' })
  const [draft, setDraft] = useState('')
  const [revision, setRevision] = useState(0)
  const [read, setRead] = useState<{ data: IndexPage<Row> | null; loading: boolean; error: ApiError | null }>({
    data: null, loading: true, error: null,
  })
  useEffect(() => {
    let active = true
    setRead({ data: null, loading: true, error: null })
    fetchIndexPage(view, query).then(data => {
      if (active) setRead({ data, loading: false, error: null })
    }).catch(error => {
      if (active) setRead({ data: null, loading: false, error: isApiError(error)
        ? error : { status: 0, detail: 'No se pudo leer la página.' } })
    })
    return () => { active = false }
  }, [view, query, revision, externalRevision])
  useEffect(() => { onDirtyChange?.(draft !== query.q); return () => onDirtyChange?.(false) }, [draft, query.q, onDirtyChange])
  const title = view === 'executions' ? 'Ejecuciones' : 'Resultados'
  return <>
    <div className="campaign-toolbar campaign-index-heading">
      <div className="campaign-index-title"><h2>{title}</h2>{headingControl}</div><button disabled={read.loading} onClick={() => setRevision(value => value + 1)}>
        {read.error ? 'Reintentar' : 'Actualizar'}
      </button>
    </div>
    <form className="campaign-filters" role="search" onSubmit={event => {
      event.preventDefault(); setQuery({ ...query, q: draft, page: 1 })
    }}>
      <label className="campaign-search">Buscar por identidad
        <input type="search" maxLength={128} value={draft} onChange={event => setDraft(event.target.value)}
          placeholder="Estrategia, configuración, campaña o candidato" />
      </label>
      <button type="submit">Buscar</button>
      <label>Estado del candidato<select value={query.state} onChange={event => setQuery({ ...query, state: event.target.value, page: 1 })}>
        <option value="">Todos</option>{states.map(state => <option key={state}>{state}</option>)}
      </select></label>
      <label>Orden de creación<select value={query.sort} onChange={event => setQuery({ ...query, sort: event.target.value as IndexQuery['sort'], page: 1 })}>
        <option value="newest">Más recientes primero</option><option value="oldest">Más antiguos primero</option>
      </select></label>
    </form>
    {read.loading && <p className="campaign-empty" role="status">Cargando {title.toLowerCase()}…</p>}
    {read.error && <ApiErrorBanner error={read.error} />}
    {!read.loading && !read.error && read.data && <>
      <p className="campaign-page-count" role="status">{read.data.total.toLocaleString('es-ES')} registros · {read.data.items.length} en esta página</p>
      {read.data.items.length ? children(read.data.items) : <p className="campaign-empty" role="status">
        {query.q || query.state ? 'No hay coincidencias para estos filtros.' : view === 'executions' ? 'No hay ejecuciones registradas.' : 'No hay resultados registrados.'}
      </p>}
      <div className="campaign-pagination" aria-label="Paginación">
        <button disabled={query.page <= 1} onClick={() => setQuery({ ...query, page: query.page - 1 })}>Anterior</button>
        <span>Página {read.data.page} · {read.data.total_pages} páginas disponibles</span>
        <button disabled={query.page >= read.data.total_pages || query.page >= 10000}
          onClick={() => setQuery({ ...query, page: query.page + 1 })}>Siguiente</button>
        {query.page > read.data.total_pages && query.page > 1 &&
          <button onClick={() => setQuery({ ...query, page: 1 })}>Volver a la primera página</button>}
      </div>
      {query.page >= 10000 && query.page < read.data.total_pages &&
        <p>Alcanzaste el límite de páginas. Acotá la búsqueda con los filtros.</p>}
    </>}
  </>
}
