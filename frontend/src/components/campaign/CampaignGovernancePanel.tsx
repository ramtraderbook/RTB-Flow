/**
 * CampaignGovernancePanel — top-level shell for the campaign governance
 * operator UI (Phase 6, `campaign-governance-layer`). READ-ONLY: consumes
 * the 5 GET endpoints of `backend_nautilus/api/campaign_routes.py` only.
 * No button/form/action anywhere in this tree mutates campaign state,
 * triggers a gate, mints, reveals the OOS window, or runs the driver — if a
 * control would need to do any of that, this slice deliberately does not
 * build it.
 *
 * Layout: campaign selector -> candidate selector -> tabs (Reporte de
 * estado / Reporte de run / Transiciones) for the selected candidate.
 */
import { useState } from 'react'
import CampaignList from './CampaignList'
import CandidateList from './CandidateList'
import StatusReportPanel from './StatusReportPanel'
import RunReportPanel from './RunReportPanel'
import TransitionLogTable from './TransitionLogTable'
import { useCampaignsList, useCampaignCandidates, useCandidateArtifacts } from './useCampaignData'
import { ACCENT, BORDER, INPUT_BG, TEXT_SECONDARY } from './campaignTheme'

const styles = {
  panel: { border: `1px solid ${BORDER}`, borderRadius: 8, padding: 12, marginBottom: 8 },
  title: {
    color: TEXT_SECONDARY,
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    marginBottom: 10,
  },
  onboard: {
    background: 'var(--color-panel-alt)',
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    padding: '8px 10px',
    marginBottom: 10,
    fontSize: 10,
    color: TEXT_SECONDARY,
    lineHeight: 1.5,
  },
  selectors: { display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8, marginBottom: 10 },
  tabRow: { display: 'flex', gap: 6, marginBottom: 10 },
  tabBtn: (active: boolean) => ({
    background: active ? ACCENT : INPUT_BG,
    border: '1px solid ' + (active ? ACCENT : BORDER),
    borderRadius: 4,
    color: active ? 'var(--color-text)' : TEXT_SECONDARY,
    fontSize: 11,
    fontWeight: 'bold' as const,
    padding: '5px 10px',
    cursor: 'pointer',
  }),
}

type Tab = 'report' | 'runReport' | 'transitions'

export default function CampaignGovernancePanel() {
  const [selectedCampaignId, setSelectedCampaignId] = useState<string | null>(null)
  const [selectedCandidateId, setSelectedCandidateId] = useState<string | null>(null)
  const [activeTab, setActiveTab] = useState<Tab>('report')

  const campaignsState = useCampaignsList()
  const candidatesState = useCampaignCandidates(selectedCampaignId)
  const artifacts = useCandidateArtifacts(selectedCampaignId, selectedCandidateId)

  const handleSelectCampaign = (campaignId: string) => {
    setSelectedCampaignId(campaignId)
    setSelectedCandidateId(null)
  }

  const tab = (id: Tab, label: string) => (
    <button
      role="tab"
      id={`campaign-tab-${id}`}
      aria-selected={activeTab === id}
      aria-controls={`campaign-tab-panel-${id}`}
      style={styles.tabBtn(activeTab === id)}
      onClick={() => setActiveTab(id)}
    >
      {label}
    </button>
  )

  return (
    <div className="bg-panel" style={styles.panel}>
      <div style={styles.title}>Gobierno de campañas</div>

      <div style={styles.onboard}>
        Vista de solo lectura sobre la capa de gobierno de campañas
        (<code>backend_nautilus/campaign/</code>): la escalera de 18 estados por la
        que pasa cada candidato, la evidencia fail-closed de cada gate, y el
        reporte de autoría-hasta-backtest. Ninguna acción de esta página avanza
        un candidato, revela la ventana out-of-sample ni mintea un YAML — eso
        requiere una superficie de escritura separada que este slice
        deliberadamente no construye.
      </div>

      <div style={styles.selectors}>
        <CampaignList
          state={campaignsState}
          selectedCampaignId={selectedCampaignId}
          onSelect={handleSelectCampaign}
        />
        <CandidateList
          state={candidatesState}
          selectedCandidateId={selectedCandidateId}
          onSelect={setSelectedCandidateId}
        />
      </div>

      {selectedCandidateId && (
        <>
          <div style={styles.tabRow} role="tablist" aria-label="Vistas del candidato">
            {tab('report', 'Reporte de estado')}
            {tab('runReport', 'Reporte de run')}
            {tab('transitions', 'Transiciones')}
          </div>

          <div
            role="tabpanel"
            id="campaign-tab-panel-report"
            aria-labelledby="campaign-tab-report"
            data-testid="campaign-tab-panel-report"
            style={{ display: activeTab === 'report' ? 'block' : 'none' }}
          >
            <StatusReportPanel state={artifacts.report} />
          </div>
          <div
            role="tabpanel"
            id="campaign-tab-panel-runReport"
            aria-labelledby="campaign-tab-runReport"
            data-testid="campaign-tab-panel-runReport"
            style={{ display: activeTab === 'runReport' ? 'block' : 'none' }}
          >
            <RunReportPanel state={artifacts.runReport} />
          </div>
          <div
            role="tabpanel"
            id="campaign-tab-panel-transitions"
            aria-labelledby="campaign-tab-transitions"
            data-testid="campaign-tab-panel-transitions"
            style={{ display: activeTab === 'transitions' ? 'block' : 'none' }}
          >
            <TransitionLogTable state={artifacts.transitions} />
          </div>
        </>
      )}
    </div>
  )
}
