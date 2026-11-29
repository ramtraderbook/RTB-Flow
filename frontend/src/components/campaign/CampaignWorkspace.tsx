import { useCallback, useEffect, useRef, useState, type CSSProperties } from 'react'
import CampaignPagedIndex from './CampaignPagedIndex'
import ResultsTable from './ResultsTable'
import CampaignActionsPanel from './CampaignActionsPanel'
import { reportUrl } from './reportUrl'
import { fetchLibraryIndex, libraryYamlUrl, isApiError,
  type ApiError, type ConfigurationLink, type ExecutionIndex, type ResultIndex, type LibraryStrategy } from './campaignApi'
import { useCandidateArtifacts } from './useCampaignData'
import ApiErrorBanner from './ApiErrorBanner'
import StatusReportPanel from './StatusReportPanel'
import RunReportPanel from './RunReportPanel'
import TransitionLogTable from './TransitionLogTable'
import { redactReservedWindowKeys } from './reservedWindowGuard'
import { tfColor } from '../../utils/colors'
import { ACCENT, BORDER, PANEL, TEXT_PRIMARY, TEXT_SECONDARY, INPUT_BG } from './campaignTheme'
import './CampaignWorkspace.css'

type View = 'executions' | 'results' | 'library'
type Identity = { campaign_id: string; candidate_id: string; state?: string; configurations?: ConfigurationLink[] }
const labels: Record<View, string> = { executions: 'Ejecuciones', results: 'Resultados', library: 'Biblioteca' }
const descriptions: Record<View, string> = {
  executions: 'Estado registrado y último intento de cada candidato.',
  results: 'Resultados finales e intentos históricos, sin mezclar sus alcances.',
  library: 'Estrategias, versiones YAML y configuraciones vinculadas.',
}
const palette = { '--campaign-accent': ACCENT, '--campaign-border': BORDER, '--campaign-panel': PANEL,
  '--campaign-text': TEXT_PRIMARY, '--campaign-muted': TEXT_SECONDARY, '--campaign-input': INPUT_BG } as CSSProperties

function Text({ value }: { value: string }) {
  const guarded = redactReservedWindowKeys(value)
  return <>{guarded.redacted && <span role="alert">Dato OOS reservado ocultado. </span>}{guarded.value}</>
}

function useIndex<T>(fetcher: () => Promise<T[]>) {
  const [state, setState] = useState<{ data: T[]; loading: boolean; error: ApiError | null }>({ data: [], loading: true, error: null })
  const generation = useRef(0)
  const mounted = useRef(false)
  const refresh = useCallback(() => {
    const id = ++generation.current
    setState({ data: [], loading: true, error: null })
    fetcher().then(data => {
      if (mounted.current && generation.current === id) setState({ data, loading: false, error: null })
    }).catch(error => {
      if (mounted.current && generation.current === id) setState({ data: [], loading: false,
        error: isApiError(error) ? error : { status: 0, detail: 'No se pudo leer el índice.' } })
    })
  }, [fetcher])
  useEffect(() => {
    mounted.current = true
    refresh()
    return () => { mounted.current = false; generation.current++ }
  }, [refresh])
  return { ...state, refresh }
}

function Configuration({ config }: { config: ConfigurationLink }) {
  return <details className="campaign-config">
    <summary>Configuración <Text value={config.config_id} /> · <span style={{ color: tfColor(config.primary_timeframe) }}>TF <Text value={config.primary_timeframe} /></span></summary>
    <p><Text value={config.strategy_id} /> · <Text value={config.symbol} /> · Entradas: 5m</p>
    <p>SHA-256: <code><Text value={config.yaml_sha256} /></code></p>
    <p><Text value={config.link_status} /> — asociación, no aprobación heredada.</p>
  </details>
}

function Evidence({ identity, revision }: { identity: Identity; revision: number }) {
  const artifacts = useCandidateArtifacts(identity.campaign_id, identity.candidate_id)
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { heading.current?.focus() }, [])
  const previousRevision = useRef(revision)
  useEffect(() => { if (previousRevision.current !== revision) { previousRevision.current = revision; artifacts.refresh() } }, [revision, artifacts.refresh])
  return <section className="campaign-evidence" aria-label="Detalle del candidato">
    <div className="campaign-toolbar">
      <h2 ref={heading} tabIndex={-1}>Evidencia de <Text value={identity.candidate_id} /></h2>
      <button onClick={artifacts.refresh}>Actualizar evidencia / reintentar</button>
    </div>
    <p>Campaña: <Text value={identity.campaign_id} />. Los reportes validan su propia evidencia; una falla no oculta las demás lecturas.</p>
    <StatusReportPanel state={artifacts.report} />
    <details><summary>Reporte de run (IS)</summary><RunReportPanel state={artifacts.runReport} /></details>
    <details><summary>Historial completo de transiciones</summary><TransitionLogTable state={artifacts.transitions} /></details>
  </section>
}

function EvaluationButton({ identity, select }: { identity: Identity; select: (row: Identity) => void }) {
  return <div className="campaign-record-actions"><a href={reportUrl(identity.campaign_id, identity.candidate_id)}>Informe completo<span aria-hidden="true"> ↗</span></a>
    <button className="campaign-evidence-button" aria-label={`Ver evidencia de ${redactReservedWindowKeys(identity.candidate_id).value}`} onClick={() => select(identity)}>Vista rápida</button></div>
}

function Runs({ rows, select }: { rows: (ExecutionIndex | ResultIndex)[]; select: (row: Identity) => void }) {
  return <ul className="campaign-rows campaign-run-rows">{rows.map(row => <li key={JSON.stringify([row.campaign_id, row.candidate_id, 'kind' in row ? row.kind : 'execution', 'gate_result_id' in row ? row.gate_result_id : null])}>
    <div className="campaign-record">
      <div className="campaign-record-identity"><span className="campaign-eyebrow">Candidato</span>
        <h3><Text value={row.candidate_id} /></h3><p>Campaña: <Text value={row.campaign_id} /></p></div>
      <div className="campaign-record-state">
    {'kind' in row ? row.kind === 'gate_attempt' ? <>
      <p>Intento histórico #{row.gate_result_id} · <Text value={row.gate_id ?? ''} /> · <Text value={row.verdict ?? ''} /></p>
      <p>Vigencia desconocida; no es resultado final. El informe muestra el estado actual del candidato.</p>
    </> : <p><Text value={row.candidate_outcome ?? 'Sin resultado'} /></p> : <>
      <p>Estado registrado: <Text value={row.state} /></p>
      <p>{row.latest_gate ? <>Último intento: <Text value={row.latest_gate.gate_id} /> · <Text value={row.latest_gate.verdict} /></> : 'Sin intentos de etapa registrados.'}</p>
    </>}
      </div>
      <EvaluationButton identity={row} select={select} />
    </div>
    {row.configurations.length === 0 && <p>Sin configuración de biblioteca vinculada.</p>}
    {row.configurations.map(config => <Configuration key={config.config_id} config={config} />)}
  </li>)}</ul>
}

function Library({ rows, select }: { rows: LibraryStrategy[]; select: (row: Identity) => void }) {
  return <ul className="campaign-rows campaign-library-grid">{rows.map(strategy => <li key={strategy.strategy_id}>
    <span className="campaign-eyebrow">Estrategia YAML</span>
    <h3><Text value={strategy.strategy_id} /></h3>
    {strategy.versions.map(version => <div className="campaign-version" key={version.yaml_sha256}>
      <div className="campaign-version-header">
        <span className="campaign-version-label">Versión registrada</span>
        <a href={libraryYamlUrl(strategy.strategy_id, version.yaml_sha256)} download={`${version.yaml_sha256}.yaml`} target="_blank" rel="noopener noreferrer">Descargar YAML exacto</a>
      </div>
      <details className="campaign-hash"><summary>Identidad SHA-256</summary>
        <p>Versión SHA-256: <code><Text value={version.yaml_sha256} /></code></p>
      </details>
      {version.configurations.length === 0 && <p>Versión importada, sin configuración registrada.</p>}
      {version.configurations.map(config => <div key={config.config_id}>
        <details className="campaign-config">
          <summary>Configuración <Text value={config.config_id} /> · <span style={{ color: tfColor(config.primary_timeframe) }}>TF <Text value={config.primary_timeframe} /></span></summary>
          <p><Text value={config.symbol} /> · Entradas: 5m. El TF es metadata del request, no otra cadencia.</p>
        </details>
        {config.links.length === 0 && <p>Sin evaluación vinculada.</p>}
        {config.links.map(link => <div className="campaign-link" key={JSON.stringify([link.campaign_id, link.candidate_id])}>
          <p><Text value={link.campaign_id} /> · <Text value={link.status} /> — asociación, no aprobación.</p>
          <EvaluationButton identity={link} select={select} />
        </div>)}
      </div>)}
    </div>)}
  </li>)}</ul>
}

function Index<T>({ fetcher, title, empty, children }: { fetcher: () => Promise<T[]>; title: string; empty: string; children: (rows: T[]) => React.ReactNode }) {
  const state = useIndex(fetcher)
  return <>
    <div className="campaign-toolbar campaign-index-heading"><h2>{title}</h2><button onClick={state.refresh} disabled={state.loading}>{state.error ? 'Reintentar' : 'Actualizar'}</button></div>
    {state.loading && <p className="campaign-empty" role="status">Cargando {title.toLowerCase()}…</p>}
    {state.error && <ApiErrorBanner error={state.error} />}
    {!state.loading && !state.error && (state.data.length ? children(state.data) : <p className="campaign-empty" role="status">{empty}</p>)}
  </>
}

export default function CampaignWorkspace() {
  const [view, setView] = useState<View>(() => {
    const requested = new URLSearchParams(window.location.search).get('view')
    return requested === 'results' || requested === 'library' ? requested : 'executions'
  })
  const [layout, setLayout] = useState<'cards' | 'table'>(() => new URLSearchParams(window.location.search).get('layout') === 'table' ? 'table' : 'cards')
  const changeLayout = (next: 'cards' | 'table') => {
    setLayout(next)
    const url = new URL(window.location.href)
    url.searchParams.set('view', 'results')
    if (next === 'table') url.searchParams.set('layout', 'table'); else url.searchParams.delete('layout')
    window.history.replaceState(window.history.state, '', url)
  }
  const [selected, setSelected] = useState<Identity | null>(null)
  const [actionsOpen, setActionsOpen] = useState(false)
  const [searchDirty, setSearchDirty] = useState(false)
  const [actionsDirty, setActionsDirty] = useState(false)
  const [revision, setRevision] = useState(0)
  const refresh = useCallback(() => setRevision(value => value + 1), [])
  useEffect(() => { if (searchDirty || actionsDirty) return; const timer = setInterval(refresh, 15000); return () => clearInterval(timer) }, [searchDirty, actionsDirty, refresh])
  return <section className="campaign-workspace" style={palette} aria-label="Campaigns">
    <header className="campaign-header">
      <div><p className="campaign-eyebrow">Estrategias / Validación</p>
        <h1>Campaigns<span aria-hidden="true">.</span></h1>
        <p className="campaign-intro">De la estrategia a la evidencia.</p>
      </div>
      <div className="campaign-access"><span className="campaign-readonly">Acciones protegidas</span>
        <p>Seguimiento de YAML y evidencia. No arma paper, testnet ni real.</p>
      </div>
    </header>
    <nav className="campaign-toolbar" aria-label="Secciones de Campaigns">
      {(Object.keys(labels) as View[]).map((id, index) => <button key={id} aria-label={labels[id]} aria-pressed={view === id} aria-controls="campaign-index"
        onClick={() => { setView(id); setSelected(null) }}><span className="campaign-nav-number" aria-hidden="true">0{index + 1}</span>
        <span>{labels[id]}</span><span className="campaign-nav-arrow" aria-hidden="true">↗</span></button>)}
    </nav>
    <div className="campaign-view-intro"><p>{descriptions[view]}</p><span>Actualización periódica y manual</span></div>
    <div id="campaign-index" key={view}>
      {view !== 'library' && <CampaignPagedIndex view={view} externalRevision={revision} onDirtyChange={setSearchDirty} headingControl={view === 'results' ? <div className="campaign-layout-toggle" role="group" aria-label="Diseño de resultados"><button aria-pressed={layout === 'cards'} onClick={() => changeLayout('cards')}>Tarjetas</button><button aria-pressed={layout === 'table'} onClick={() => changeLayout('table')}>Tabla</button></div> : undefined}>{rows => view === 'results' && layout === 'table' ? <ResultsTable rows={rows as ResultIndex[]} /> : <Runs rows={rows} select={setSelected} />}</CampaignPagedIndex>}
      {view === 'library' && <Index fetcher={fetchLibraryIndex} title="Biblioteca" empty="No hay estrategias registradas.">{rows => <Library rows={rows} select={setSelected} />}</Index>}
    </div>
    <p className="campaign-disclaimer"><span aria-hidden="true">ⓘ </span>Índice de estado; no certifica evidencia ni rentabilidad. Abrí el detalle para ver cada etapa y sus motivos.</p>
    <button onClick={() => setActionsOpen(value => !value)}>{actionsOpen ? 'Cerrar consola' : 'Consola operativa'}</button>
    {actionsOpen && <CampaignActionsPanel selected={selected} onRefresh={refresh} revision={revision} onDirtyChange={setActionsDirty} />}
    {selected && <Evidence key={JSON.stringify([selected.campaign_id, selected.candidate_id])} identity={selected} revision={revision} />}
  </section>
}
