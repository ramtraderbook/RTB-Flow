import { lazy, Suspense } from 'react'
import { Routes, Route } from 'react-router-dom'
import useWebSocket from './hooks/useWebSocket'
import useStore from './hooks/useStore'
import useSignalDetector from './hooks/useSignalDetector'
import useAlertDetector from './hooks/useAlertDetector'
import useSparklineSampler from './hooks/useSparklineSampler'
import useGeneratorProgressSync from './hooks/useGeneratorProgressSync'
import useLabGeneratorProgress from './hooks/useLabGeneratorProgress'
import { getAppProfile } from './config/appProfile'
import Header from './components/Header'
import Footer from './components/Footer'
import ToastStack from './components/alerts/ToastStack'
import TradingPage from './pages/TradingPage'
import AnalysisPage from './pages/AnalysisPage'
import GeneratorPage from './pages/GeneratorPage'
import IndicatorCachePage from './pages/IndicatorCachePage'
import NautilusPage from './pages/NautilusPage'
import NautilusLivePage from './pages/NautilusLivePage'
import BacktestPaperComparatorPage from './pages/BacktestPaperComparatorPage'
import RobustnessPage from './pages/RobustnessPage'
import FleetPage from './pages/FleetPage'
import SetupProbabilityPage from './pages/SetupProbabilityPage'
import CampaignPage from './pages/CampaignPage'
import CampaignReportPage from './pages/CampaignReportPage'

const ModelPage = lazy(() => import('./pages/ModelPage'))

function GeneratorProgressSync() {
  useGeneratorProgressSync()
  return null
}

function LabGeneratorProgress() {
  useLabGeneratorProgress()
  return null
}

export default function App() {
  useWebSocket()
  useSignalDetector()
  useAlertDetector()
  useSparklineSampler()
  const profile = getAppProfile()
  const connected = useStore((s) => s.connected)

  return (
    <div
      style={{
        display: 'flex',
        flexDirection: 'column',
        height: '100vh',
        backgroundColor: 'var(--color-bg)',
        opacity: connected ? 1 : 0.75,
        transition: 'opacity 0.3s ease',
      }}
    >
      {profile !== 'data' && <GeneratorProgressSync />}
      {profile === 'lab' && <LabGeneratorProgress />}
      <Header />

      <main
        style={{
          marginTop: '62px',
          marginBottom: '32px',
          flex: 1,
          overflow: 'hidden',
        }}
      >
        <Routes>
          <Route path="/" element={profile === 'lab' ? <GeneratorPage /> : <TradingPage />} />
          <Route
            path="/modelo"
            element={<Suspense fallback={<div style={{ padding: 16, color: 'var(--color-text-secondary)', fontFamily: 'monospace', fontSize: 12 }}>Cargando modelo…</div>}><ModelPage /></Suspense>}
          />
          {profile !== 'data' && <>
          <Route path="/analysis" element={<AnalysisPage />} />
          <Route path="/generator" element={<GeneratorPage />} />
          <Route path="/indicator-cache" element={<IndicatorCachePage />} />
          <Route path="/nautilus" element={<NautilusPage />} />
          <Route path="/nautilus/live" element={<NautilusLivePage />} />
          <Route path="/nautilus/compare" element={<BacktestPaperComparatorPage />} />
          <Route path="/robustness" element={<RobustnessPage />} />
          <Route path="/setup-probability" element={<SetupProbabilityPage />} />
          <Route path="/fleet" element={<FleetPage />} />
          <Route path="/campaigns" element={<CampaignPage />} />
          <Route path="/campaigns/:campaignId/candidates/:candidateId/report" element={<CampaignReportPage />} />
          </>}
        </Routes>
      </main>

      <Footer />
      <ToastStack />
    </div>
  )
}
