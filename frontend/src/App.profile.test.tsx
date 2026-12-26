import { render, screen, cleanup } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import App from './App'

const hooks = vi.hoisted(() => ({ market: vi.fn(), progress: vi.fn(), labProgress: vi.fn() }))
vi.mock('./hooks/useLabGeneratorProgress', () => ({ default: hooks.labProgress }))
vi.mock('./hooks/useWebSocket', () => ({ default: hooks.market }))
vi.mock('./hooks/useGeneratorProgressSync', () => ({ default: hooks.progress }))
vi.mock('./hooks/useSignalDetector', () => ({ default: vi.fn() }))
vi.mock('./hooks/useAlertDetector', () => ({ default: vi.fn() }))
vi.mock('./hooks/useSparklineSampler', () => ({ default: vi.fn() }))
vi.mock('./hooks/useStore', () => ({ default: (selector: any) => selector({ connected: true, price: {}, indicators: {} }) }))
vi.mock('./components/alerts/AlertsMenu', () => ({ default: () => null }))
vi.mock('./components/LayoutPresetSelector', () => ({ default: () => null }))
vi.mock('./components/WorkspaceControls', () => ({ WorkspaceModeToggleButton: () => null, WorkspaceResetButton: () => null }))
vi.mock('./components/Footer', () => ({ default: () => null }))
vi.mock('./components/alerts/ToastStack', () => ({ default: () => null }))
vi.mock('./pages/TradingPage', () => ({ default: () => <div>Trading page</div> }))
vi.mock('./pages/AnalysisPage', () => ({ default: () => <div>Analysis page</div> }))
vi.mock('./pages/GeneratorPage', () => ({ default: () => <div>Generator page</div> }))
vi.mock('./pages/IndicatorCachePage', () => ({ default: () => <div>Cache page</div> }))
vi.mock('./pages/NautilusPage', () => ({ default: () => <div>Nautilus page</div> }))
vi.mock('./pages/NautilusLivePage', () => ({ default: () => <div>Live page</div> }))
vi.mock('./pages/BacktestPaperComparatorPage', () => ({ default: () => <div>Compare page</div> }))
vi.mock('./pages/RobustnessPage', () => ({ default: () => <div>Robustness page</div> }))
vi.mock('./pages/FleetPage', () => ({ default: () => <div>Fleet page</div> }))
vi.mock('./pages/SetupProbabilityPage', () => ({ default: () => <div>Probability page</div> }))
vi.mock('./pages/CampaignPage', () => ({ default: () => <div>Campaign page</div> }))
vi.mock('./pages/CampaignReportPage', () => ({ default: () => <div>Report page</div> }))
vi.mock('./pages/ModelPage', () => ({ default: () => <div>Model page</div> }))

const labRoutes = ['/analysis', '/generator', '/indicator-cache', '/nautilus', '/nautilus/live', '/nautilus/compare', '/robustness', '/setup-probability', '/fleet', '/campaigns', '/campaigns/a/candidates/b/report']
const labLabels = ['AI', 'GEN', 'CACHE', 'NAUTILUS', 'LIVE', 'COMPARE', 'ROBUSTNESS', 'PROBABILIDAD', 'FLEET', 'CAMPAIGNS']
function show(path: string) { return render(<MemoryRouter initialEntries={[path]}><App /></MemoryRouter>) }

describe('app profiles', () => {
  beforeEach(() => { hooks.market.mockClear(); hooks.progress.mockClear(); hooks.labProgress.mockClear() })
  afterEach(() => { cleanup(); vi.unstubAllEnvs() })
  it('Data renders only trading navigation and keeps market hooks without generator polling', () => {
    vi.stubEnv('VITE_APP_PROFILE', 'data')
    show('/')
    expect(screen.getByText('Trading page')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'TRADING' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'MODELO' })).toBeTruthy()
    for (const name of labLabels) expect(screen.queryByRole('link', { name })).toBeNull()
    expect(hooks.market).toHaveBeenCalled()
    expect(hooks.progress).not.toHaveBeenCalled()
    expect(hooks.labProgress).not.toHaveBeenCalled()
  })
  it.each(labRoutes)('Data does not expose %s', (path) => {
    vi.stubEnv('VITE_APP_PROFILE', 'data')
    show(path)
    expect(screen.queryByText(/^(Analysis|Generator|Cache|Nautilus|Live|Compare|Robustness|Probability|Fleet|Campaign|Report) page$/)).toBeNull()
    expect(hooks.progress).not.toHaveBeenCalled()
  })
  it('Lab root shows Generator, Lab navigation and polling with market feed', () => {
    vi.stubEnv('VITE_APP_PROFILE', 'lab')
    show('/')
    expect(screen.getByText('Generator page')).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'TRADING' })).toBeNull()
    expect(screen.getByRole('link', { name: 'MODELO' })).toBeTruthy()
    for (const name of labLabels) expect(screen.getByRole('link', { name })).toBeTruthy()
    expect(hooks.market).toHaveBeenCalled()
    expect(hooks.progress).toHaveBeenCalled()
    expect(hooks.labProgress).toHaveBeenCalled()
  })
  it('unset profile preserves trading root, all navigation and polling', () => {
    vi.stubEnv('VITE_APP_PROFILE', '')
    show('/')
    expect(screen.getByText('Trading page')).toBeTruthy()
    expect(screen.getByRole('link', { name: 'TRADING' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'MODELO' })).toBeTruthy()
    for (const name of labLabels) expect(screen.getByRole('link', { name })).toBeTruthy()
    expect(hooks.market).toHaveBeenCalled()
    expect(hooks.progress).toHaveBeenCalled()
    expect(hooks.labProgress).not.toHaveBeenCalled()
  })
  it.each(labRoutes)('Lab and default retain %s', (path) => {
    for (const profile of ['lab', '']) {
      vi.stubEnv('VITE_APP_PROFILE', profile)
      const view = show(path)
      expect(screen.getByText(/^(Analysis|Generator|Cache|Nautilus|Live|Compare|Robustness|Probability|Fleet|Campaign|Report) page$/)).toBeTruthy()
      view.unmount()
    }
  })
  it.each(['data', 'lab', ''])('exposes the lazy /modelo route in profile %s', async (profile) => {
    vi.stubEnv('VITE_APP_PROFILE', profile)
    show('/modelo')
    expect(await screen.findByText('Model page')).toBeTruthy()
  })
})
