import { useEffect, useRef } from 'react'
import { useLocation } from 'react-router-dom'
import { CampaignErrorBoundary } from './CampaignPage'
import { useCandidateArtifacts } from '../components/campaign/useCampaignData'
import StatusReportPanel from '../components/campaign/StatusReportPanel'
import PerformanceReport from '../components/campaign/report/PerformanceReport'
import StageInsights from '../components/campaign/report/StageInsights'
import StressPanel from '../components/campaign/report/StressPanel'
import WfoPolicyPanel from '../components/campaign/report/WfoPolicyPanel'
import MonteCarloPanel, { type MonteCarloEvidence } from '../components/campaign/report/MonteCarloPanel'
import ObservabilityPanel, { type Observability } from '../components/campaign/report/ObservabilityPanel'
import TrueWfoPanel, { type TrueWfoEvidence, type SearchCost } from '../components/campaign/report/TrueWfoPanel'
import { formatNumber } from '../utils/formatNumber'
import { ACCENT, BORDER, PANEL, TEXT_PRIMARY, TEXT_SECONDARY, verdictChrome } from '../components/campaign/campaignTheme'
import type { CSSProperties } from 'react'
import ApiErrorBanner from '../components/campaign/ApiErrorBanner'
import RunReportPanel from '../components/campaign/RunReportPanel'
import TransitionLogTable from '../components/campaign/TransitionLogTable'
import { redactReservedWindowKeys } from '../components/campaign/reservedWindowGuard'
import '../components/campaign/CampaignReport.css'

const sections = [
  { id: 'balance', title: 'Balance' }, { id: 'metrics', title: 'Métricas' },
  { id: 'breakdowns', title: 'Desglose' }, { id: 'operation', title: 'Cómo opera' },
  { id: 'trades', title: 'Operaciones' }, { id: 'wfo', title: 'Walk-forward' },
  { id: 'true-wfo', title: 'True WFO' }, { id: 'wfo-policy', title: 'Política WFO' }, { id: 'monte-carlo', title: 'Monte Carlo' }, { id: 'observability', title: 'Observabilidad' },
  { id: 'sensitivity', title: 'Sensibilidad' }, { id: 'scenarios', title: 'Escenarios' }, { id: 'latency', title: 'Latencia' },
  { id: 'oos', title: 'OOS' }, { id: 'history', title: 'Evidencia' },
]
const text = (value: string) => redactReservedWindowKeys(value).value

function ReportBody({ campaignId, candidateId, search }: { campaignId: string; candidateId: string; search: string }) {
  const artifacts = useCandidateArtifacts(campaignId, candidateId, { performance: true, stress: true })
  const requestedLayout = new URLSearchParams(search).get('layout')
  let referrerLayout: string | null = null
  try { const referrer = new URL(document.referrer); if (referrer.origin === window.location.origin && referrer.pathname === '/campaigns') referrerLayout = referrer.searchParams.get('layout') } catch { /* no usable referrer */ }
  const tableLayout = (requestedLayout ?? referrerLayout) === 'table'
  const heading = useRef<HTMLHeadingElement>(null)
  useEffect(() => { heading.current?.focus() }, [])
  const matches = (data: { campaign_id: string; candidate_id: string } | null) =>
    !data || (data.campaign_id === campaignId && data.candidate_id === candidateId)
  const reportMismatch = !matches(artifacts.report.data)
  const runMismatch = !matches(artifacts.runReport.data)
  const performanceMismatch = !matches(artifacts.performance.data)
  const report = reportMismatch ? { data: null, loading: false, error: {
    status: 409, detail: 'La identidad de la evidencia no corresponde a esta evaluación.',
  } } : artifacts.report
  const run = runMismatch ? { data: null, loading: false, error: {
    status: 409, detail: 'La identidad del run no corresponde a esta evaluación.',
  } } : artifacts.runReport
  const trueWfo = report.data?.stages.find(stage => stage.gate_id === 'true_wfo')
  const trueWfoDetails = trueWfo?.details as TrueWfoEvidence | null | undefined
  const replay = performanceMismatch ? null : artifacts.performance.data?.replay
  const chrome = verdictChrome(replay?.verdict)
  const kpis: [string, string][] = [['PnL neto', 'total_pnl'], ['PnL c/haircut', 'total_pnl_haircut'], ['PF', 'profit_factor'], ['WR %', 'win_rate'], ['DD máx %', 'max_drawdown_pct'], ['Trades', 'total_trades'], ['Sharpe', 'sharpe_ratio']]
  const palette = { '--report-accent': ACCENT, '--report-border': BORDER, '--report-panel': PANEL, '--report-text': TEXT_PRIMARY, '--report-muted': TEXT_SECONDARY } as CSSProperties
  return <article className="campaign-report" style={palette}>
    <a className="campaign-report-back" href={tableLayout ? '/campaigns?view=results&layout=table' : '/campaigns?view=results'}><span aria-hidden="true">← </span>Volver a resultados</a>
    <header className="report-hero">
      <p className="campaign-report-eyebrow">Campaigns / Evidencia de evaluación</p>
      <h1 ref={heading} tabIndex={-1}>Informe de {text(candidateId)}</h1>
      <p>Campaña: {text(campaignId)} · Solo lectura · <span className="report-verdict" style={{ background: chrome.bg, color: chrome.fg }}>{replay?.verdict ? text(replay.verdict) : 'No disponible'}</span></p>
      <p>Ventana IS: {replay?.window ? `${text(replay.window.from)} – ${text(replay.window.to)}` : 'No disponible'}</p>
      <div className="report-kpis">{kpis.map(([label, key]) => { const value = replay?.metrics[key]; return <div key={key}><span>{label}</span><strong>{typeof value === 'number' && Number.isFinite(value) ? formatNumber(value, key === 'total_trades' ? 0 : 2) : 'No disponible'}</strong></div> })}</div>
      <button onClick={artifacts.refresh}>Actualizar informe</button>
    </header>
    <nav aria-label="Secciones del informe">
      <a href="#report-summary">Resumen</a>
      {sections.map(section => <a key={section.id} href={'#report-' + section.id}>{section.title}</a>)}
    </nav>
    <section id="report-summary">
      <h2>Resumen de la evaluación</h2>
      <p>Estado registrado: <strong>{report.data ? text(report.data.current_state) : 'No disponible'}</strong>.
        La evidencia corresponde a este candidato, no a todas las versiones de la estrategia.</p>
      <p>No arma paper, testnet ni real. Los datos faltantes no se sustituyen por ceros ni por resultados simulados.</p>
      {(reportMismatch || runMismatch) && <p role="alert" aria-label="Identidad del informe">La evidencia recibida no corresponde a esta evaluación.</p>}
      {report.error && <ApiErrorBanner error={report.error} />}
      {run.error && <ApiErrorBanner error={run.error} />}
    </section>
    {performanceMismatch && <p role="alert">La identidad del rendimiento no corresponde a esta evaluación.</p>}
    {artifacts.performance.loading && <p role="status">Cargando rendimiento…</p>}
    {artifacts.performance.error && <ApiErrorBanner error={artifacts.performance.error} />}
    {!performanceMismatch && artifacts.performance.data && <PerformanceReport data={artifacts.performance.data} oosStatus={run.data?.oos_status} />}
    <TrueWfoPanel data={trueWfo?.present && trueWfoDetails?.rule === 'true-wfo-v1' ? trueWfoDetails : null} searchCost={(run.data as (typeof run.data & { search_cost?: SearchCost }))?.search_cost} error={!!report.error} loading={report.loading} />
    <WfoPolicyPanel policy={(run.data as (typeof run.data & { wfo_policy?: Record<string, unknown> }))?.wfo_policy} />
    <MonteCarloPanel data={(run.data as (typeof run.data & { monte_carlo?: MonteCarloEvidence }))?.monte_carlo} error={!!run.error} loading={run.loading} />
    <ObservabilityPanel data={(run.data as (typeof run.data & { observability?: Observability }))?.observability} error={!!run.error} loading={run.loading} />
    <StageInsights sensitivity={report.data?.stages.find(stage => stage.gate_id === 'sensitivity')} />
    <StressPanel state={artifacts.stress} />
    <section id="report-history"><h2>Evidencia y límites de lectura</h2>
      <p><strong>Ausencia explícita, no ceros.</strong> Los datos no disponibles no representan resultados nulos ni aprobación.</p>
      <details><summary>Reporte de estado y etapas</summary><StatusReportPanel state={report} /></details>
      <details><summary>Reporte de run (IS)</summary><RunReportPanel state={run} /></details>
      <details><summary>Trazabilidad: transiciones</summary><TransitionLogTable state={artifacts.transitions} /></details>
    </section>
  </article>
}

export default function CampaignReportPage() {
  // Read raw path segments: router params additionally unescape literal %2F.
  // Exactly one decode preserves admitted IDs such as "candidate%2Fraw".
  const { pathname, search } = useLocation()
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
    <ReportBody key={identity} campaignId={campaignId} candidateId={candidateId} search={search} />
  </CampaignErrorBoundary></div>
}
