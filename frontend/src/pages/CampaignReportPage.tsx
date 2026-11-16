import { useEffect, useRef } from 'react'
import { useLocation } from 'react-router-dom'
import { CampaignErrorBoundary } from './CampaignPage'
import { useCandidateArtifacts } from '../components/campaign/useCampaignData'
import StatusReportPanel from '../components/campaign/StatusReportPanel'
import RunReportPanel from '../components/campaign/RunReportPanel'
import TransitionLogTable from '../components/campaign/TransitionLogTable'
import { redactReservedWindowKeys } from '../components/campaign/reservedWindowGuard'
import '../components/campaign/CampaignReport.css'

const sections = [
  { id: 'backtest', title: 'Backtesting IS', gates: ['smoke', 'cribado', 'replay'],
    note: 'Smoke y Cribado describen actividad, no rentabilidad validada. El reporte no expone series de operaciones y curvas de equity.' },
  { id: 'wfo', title: 'Walk-forward', gates: ['wfo'],
    note: 'Evidencia persistida del gate. Las series de folds no están disponibles en este reporte.' },
  { id: 'sensitivity', title: 'Sensibilidad y Monte Carlo', gates: ['sensitivity'],
    note: 'Bootstrap, Monte Carlo y PBO son diagnósticos cuando así los declara la evidencia; no equivalen a aprobación. Este reporte no expone muestras ni distribuciones Monte Carlo.' },
  { id: 'scenarios', title: 'Escenarios de robustez', gates: ['scenarios'],
    note: 'Resultados registrados, sin recalcular umbrales ni simular escenarios ausentes.' },
  { id: 'oos', title: 'Out-of-sample', gates: ['oos'],
    note: 'La ventana reservada permanece oculta. Una etapa ausente no es una aprobación.' },
]
const known = new Set(sections.flatMap(section => section.gates))
const text = (value: string) => redactReservedWindowKeys(value).value

function ReportBody({ campaignId, candidateId }: { campaignId: string; candidateId: string }) {
  const artifacts = useCandidateArtifacts(campaignId, candidateId)
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { heading.current?.focus() }, [])
  const matches = (data: { campaign_id: string; candidate_id: string } | null) =>
    !data || (data.campaign_id === campaignId && data.candidate_id === candidateId)
  const reportMismatch = !matches(artifacts.report.data)
  const runMismatch = !matches(artifacts.runReport.data)
  const report = reportMismatch ? { data: null, loading: false, error: {
    status: 409, detail: 'La identidad de la evidencia no corresponde a esta evaluación.',
  } } : artifacts.report
  const run = runMismatch ? { data: null, loading: false, error: {
    status: 409, detail: 'La identidad del run no corresponde a esta evaluación.',
  } } : artifacts.runReport
  const extra = report.data?.stages.filter(stage => !known.has(stage.gate_id)) ?? []
  return <article className="campaign-report">
    <a className="campaign-report-back" href="/campaigns?view=results"><span aria-hidden="true">← </span>Volver a resultados</a>
    <header>
      <p className="campaign-report-eyebrow">Campaigns / Evidencia de evaluación</p>
      <h1 ref={heading} tabIndex={-1}>Informe de {text(candidateId)}</h1>
      <p>Campaña: {text(campaignId)} · Solo lectura</p>
      <button onClick={artifacts.refresh}>Actualizar informe</button>
    </header>
    <nav aria-label="Secciones del informe">
      <a href="#report-summary">Resumen</a>
      {sections.map(section => <a key={section.id} href={'#report-' + section.id}>{section.title}</a>)}
      <a href="#report-history">Trazabilidad</a>
    </nav>
    <section id="report-summary">
      <h2>Resumen de la evaluación</h2>
      <p>Estado registrado: <strong>{report.data ? text(report.data.current_state) : 'No disponible'}</strong>.
        La evidencia corresponde a este candidato, no a todas las versiones de la estrategia.</p>
      <p>No arma paper, testnet ni real. Los datos faltantes no se sustituyen por ceros ni por resultados simulados.</p>
      {(reportMismatch || runMismatch) && <p role="alert" aria-label="Identidad del informe">La evidencia recibida no corresponde a esta evaluación.</p>}
      {!report.data && <StatusReportPanel state={report} />}
      <RunReportPanel state={run} />
      <p className="campaign-report-note">Las métricas IS de este panel provienen de Smoke; no son un resumen financiero del Replay. Revisá la evidencia de Replay en Backtesting IS.</p>
    </section>
    {sections.map(section => {
      const stages = report.data?.stages.filter(stage => section.gates.includes(stage.gate_id)) ?? []
      return <section id={'report-' + section.id} key={section.id}>
        <h2>{section.title}</h2><p className="campaign-report-note">{section.note}</p>
        {report.data && stages.length > 0
          ? <StatusReportPanel state={{ ...report, data: { ...report.data, stages } }} />
          : <p className="campaign-report-absent">{report.data ? 'Esta sección no tiene etapas incluidas en el reporte.' : 'Evidencia no disponible: revisá el estado de lectura del reporte.'}</p>}
      </section>
    })}
    {report.data && extra.length > 0 && <section>
      <h2>Etapas adicionales</h2><StatusReportPanel state={{ ...report, data: { ...report.data, stages: extra } }} />
    </section>}
    <section id="report-history"><h2>Trazabilidad</h2>
      <p>Historial registrado de transiciones. Los intentos históricos no reemplazan el resultado actual.</p>
      <TransitionLogTable state={artifacts.transitions} />
    </section>
  </article>
}

export default function CampaignReportPage() {
  // Read raw path segments: router params additionally unescape literal %2F.
  // Exactly one decode preserves admitted IDs such as "candidate%2Fraw".
  const { pathname } = useLocation()
  const match = /^\/campaigns\/([^/]+)\/candidates\/([^/]+)\/report\/?$/.exec(pathname)
  let campaignId: string, candidateId: string
  try {
    if (!match) throw new Error('invalid report route')
    campaignId = decodeURIComponent(match[1])
    candidateId = decodeURIComponent(match[2])
  } catch {
    return <p role="alert">Dirección del informe no válida.</p>
  }
  const identity = JSON.stringify([campaignId, candidateId])
  return <div className="campaign-report-shell"><CampaignErrorBoundary key={identity}>
    <ReportBody key={identity} campaignId={campaignId} candidateId={candidateId} />
  </CampaignErrorBoundary></div>
}
