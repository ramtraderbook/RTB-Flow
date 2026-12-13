/**
 * SetupProbabilityPanel — shell for the Setup Probability Engine (SPE):
 * tablist (Scenario Board | Study Explorer | Books/Build), mirroring
 * `components/robustness/RobustnessPanel.tsx`'s composition (design.md
 * Decision I) — tabs stay MOUNTED and are hidden via CSS instead of
 * conditionally rendered, so a launched build job survives a tab switch.
 *
 * A11y: role="tablist"/"tab"/"tabpanel" with aria-selected/aria-controls,
 * matching RobustnessPanel.tsx verbatim.
 *
 * The honesty footer lives here (not per-tab) so it is visible regardless
 * of which tab is active — spec.md's disclaimer is a standing reminder,
 * not a one-tab caveat (HARD CONSTRAINT: SPE output must never read as
 * live PnL/edge).
 *
 * spe-ui-upgrade — the footer used to be a hardcoded Spanish string even
 * though EVERY `research_routes.py` response already carries a
 * server-computed `disclaimer` field (`DISCLAIMER` constant). Renders the
 * server-provided text when available (via `useStudies()`'s `/studies`
 * call, the cheapest already-fetched endpoint), falling back to the
 * hardcoded string only when the backend hasn't answered yet / is
 * unreachable — never a blank footer.
 */
import { useState } from 'react'
import ScenarioBoard from './ScenarioBoard'
import StudyExplorer from './StudyExplorer'
import BooksBuildTab from './BooksBuildTab'
import { useStudies } from '../../hooks/useSetupProbability'
import { CHROME_ACCENT, BORDER, INPUT_BG, TEXT_SECONDARY, TEXT_MUTED, PANEL_ALT } from './setupProbabilityTheme'

const FALLBACK_DISCLAIMER =
  'Frecuencias empíricas sobre BTCUSDT histórico. No es edge en vivo. No es PnL de Cribado. No ' +
  'es consejo financiero.'

const styles = {
  panel: {
    border: `1px solid ${BORDER}`,
    borderRadius: 8,
    padding: 12,
    marginBottom: 8,
  },
  title: {
    color: TEXT_SECONDARY,
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    marginBottom: 10,
  },
  tabRow: { display: 'flex', gap: 6, marginBottom: 10 },
  tabBtn: (active: boolean) => ({
    background: active ? CHROME_ACCENT : INPUT_BG,
    border: '1px solid ' + (active ? CHROME_ACCENT : BORDER),
    borderRadius: 4,
    color: active ? 'white' : TEXT_SECONDARY,
    fontSize: 11,
    fontWeight: 'bold' as const,
    padding: '5px 10px',
    cursor: 'pointer',
  }),
  footer: {
    marginTop: 12,
    padding: '8px 10px',
    background: PANEL_ALT,
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    color: TEXT_MUTED,
    fontSize: 10,
    fontStyle: 'italic' as const,
    lineHeight: 1.5,
  },
}

type Tab = 'scenarioBoard' | 'studyExplorer' | 'booksBuild'

function SetupProbabilityPanel() {
  const [activeTab, setActiveTab] = useState<Tab>('scenarioBoard')
  const { disclaimer } = useStudies()

  const tab = (id: Tab, label: string) => (
    <button
      role="tab"
      id={`sp-tab-${id}`}
      aria-selected={activeTab === id}
      aria-controls={`sp-tab-panel-${id}`}
      style={styles.tabBtn(activeTab === id)}
      onClick={() => setActiveTab(id)}
    >
      {label}
    </button>
  )

  return (
    <div className="bg-panel" style={styles.panel}>
      <div style={styles.title}>Setup Probability Engine</div>

      <div style={styles.tabRow} role="tablist" aria-label="Setup Probability Engine">
        {tab('scenarioBoard', 'Scenario Board')}
        {tab('studyExplorer', 'Study Explorer')}
        {tab('booksBuild', 'Books/Build')}
      </div>

      {/*
        Tabs stay MOUNTED and are hidden via CSS (display:none) instead of
        conditionally rendered — unmounting Books/Build on switch would drop
        a launched build job's state (RobustnessPanel.tsx precedent).
      */}
      <div
        role="tabpanel"
        id="sp-tab-panel-scenarioBoard"
        aria-labelledby="sp-tab-scenarioBoard"
        data-testid="sp-tab-panel-scenarioBoard"
        style={{ display: activeTab === 'scenarioBoard' ? 'block' : 'none' }}
      >
        <ScenarioBoard />
      </div>
      <div
        role="tabpanel"
        id="sp-tab-panel-studyExplorer"
        aria-labelledby="sp-tab-studyExplorer"
        data-testid="sp-tab-panel-studyExplorer"
        style={{ display: activeTab === 'studyExplorer' ? 'block' : 'none' }}
      >
        <StudyExplorer />
      </div>
      <div
        role="tabpanel"
        id="sp-tab-panel-booksBuild"
        aria-labelledby="sp-tab-booksBuild"
        data-testid="sp-tab-panel-booksBuild"
        style={{ display: activeTab === 'booksBuild' ? 'block' : 'none' }}
      >
        <BooksBuildTab />
      </div>

      <div style={styles.footer} data-testid="sp-honesty-footer">
        {disclaimer || FALLBACK_DISCLAIMER}
      </div>
    </div>
  )
}

export default SetupProbabilityPanel
