/**
 * BacktestPaperComparatorPage — /nautilus/compare
 *
 * Orchestrates BacktestRunPicker + PaperSessionPicker, runs the pure
 * tradeMatcher, and renders the summary strip + trade diff table. Frontend-only,
 * no new backend endpoints (spec: sdd/backtest-paper-comparator).
 */
import { useMemo, useState, type CSSProperties } from 'react'
import BacktestRunPicker from '../components/nautilus/compare/BacktestRunPicker'
import PaperSessionPicker from '../components/nautilus/compare/PaperSessionPicker'
import ComparatorSummaryStrip from '../components/nautilus/compare/ComparatorSummaryStrip'
import TradeDiffTable from '../components/nautilus/compare/TradeDiffTable'
import { matchTrades } from '../utils/tradeMatcher'

// Session summaries carry no explicit start-time field (backend
// _discover_sessions only exposes session_id/strategy/status/heartbeat_ts/...).
// session_id follows the convention "{strategy}_{YYYYMMDD}_{HHMMSS}" — parse the
// trailing date/time as a best-effort session start (design Q-6.2 approximation).
function parseSessionStart(sessionId) {
  if (!sessionId) return null
  const m = /_(\d{8})_(\d{6})$/.exec(sessionId)
  if (!m) return null
  const [, ymd, hms] = m
  const iso = `${ymd.slice(0, 4)}-${ymd.slice(4, 6)}-${ymd.slice(6, 8)}T${hms.slice(0, 2)}:${hms.slice(2, 4)}:${hms.slice(4, 6)}Z`
  const parsed = Date.parse(iso)
  return Number.isNaN(parsed) ? null : parsed
}

function windowsOverlap(run, session) {
  if (!run?.date_from || !run?.date_to) return true // insufficient data → do not warn
  const runFrom = Date.parse(run.date_from)
  const runTo = Date.parse(run.date_to)
  if (Number.isNaN(runFrom) || Number.isNaN(runTo)) return true

  // Approximation per design Q-6.2: session window is [start, now) since a
  // running session has no fixed end time.
  const sessionStart = parseSessionStart(session?.session_id)
  if (sessionStart === null) return true // cannot approximate → do not warn
  const sessionEnd = Date.now()

  return runFrom <= sessionEnd && sessionStart <= runTo
}

export default function BacktestPaperComparatorPage() {
  const [selectedRun, setSelectedRun] = useState(null)
  const [backtestTrades, setBacktestTrades] = useState([])

  const [selectedSessionId, setSelectedSessionId] = useState(null)
  const [selectedSession, setSelectedSession] = useState(null)
  const [paperTrades, setPaperTrades] = useState([])

  const handleBacktestSelect = (run, trades) => {
    setSelectedRun(run)
    setBacktestTrades(trades)
  }

  const handlePaperSelectId = (sessionId) => {
    setSelectedSessionId(sessionId)
    if (!sessionId) {
      setSelectedSession(null)
      setPaperTrades([])
    }
  }

  const handlePaperTradesChange = (session, trades) => {
    setSelectedSession(session)
    setPaperTrades(trades)
  }

  const bothSelected = Boolean(selectedRun && selectedSessionId)

  const matchResult = useMemo(() => {
    if (!bothSelected) return null
    return matchTrades(backtestTrades, paperTrades)
  }, [bothSelected, backtestTrades, paperTrades])

  const strategyMismatch = bothSelected &&
    selectedRun?.strategy && selectedSession?.strategy &&
    selectedRun.strategy !== selectedSession.strategy

  const windowMismatch = bothSelected && !windowsOverlap(selectedRun, selectedSession)

  return (
    <div className="text-fg" style={S.page}>
      <h1 style={S.title}>BACKTEST vs PAPER — COMPARADOR</h1>

      <div style={S.pickers}>
        <BacktestRunPicker selectedRunId={selectedRun?.run_id} onSelect={handleBacktestSelect} />
        <PaperSessionPicker
          selectedSessionId={selectedSessionId}
          onSelectId={handlePaperSelectId}
          onTradesChange={handlePaperTradesChange}
        />
      </div>

      {!bothSelected && (
        <div style={S.hint}>Seleccioná un run de backtest y una sesión paper para comparar.</div>
      )}

      {bothSelected && (
        <>
          {(strategyMismatch || windowMismatch) && (
            <div style={S.warnings}>
              {strategyMismatch && (
                <div style={S.warning}>
                  ⚠ Las estrategias no coinciden ({selectedRun.strategy} vs {selectedSession.strategy}) — la comparación puede no ser significativa.
                </div>
              )}
              {windowMismatch && (
                <div style={S.warning}>
                  ⚠ Las ventanas temporales no se solapan — los trades pueden aparecer todos como no emparejados.
                </div>
              )}
            </div>
          )}

          <ComparatorSummaryStrip
            backtestTrades={backtestTrades}
            paperTrades={paperTrades}
            matchResult={matchResult}
          />

          <TradeDiffTable
            matched={matchResult?.matched || []}
            unmatchedBacktest={matchResult?.unmatchedBacktest || []}
            unmatchedPaper={matchResult?.unmatchedPaper || []}
          />
        </>
      )}
    </div>
  )
}

const S: Record<string, CSSProperties> = {
  page: { padding: '16px 20px', height: '100%', overflowY: 'auto' },
  title: {
    fontFamily: 'monospace',
    fontSize: 14,
    fontWeight: 700,
    letterSpacing: '0.08em',
    color: 'var(--color-text)',
    marginBottom: 16,
  },
  pickers: { display: 'flex', gap: 24, marginBottom: 16, flexWrap: 'wrap' },
  hint: {
    fontFamily: 'monospace',
    fontSize: 12,
    color: 'var(--color-text-muted)',
    padding: '24px 0',
    textAlign: 'center',
  },
  warnings: { display: 'flex', flexDirection: 'column', gap: 6, marginBottom: 12 },
  warning: {
    fontFamily: 'monospace',
    fontSize: 11,
    color: '#f59e0b',
    background: 'rgba(245,158,11,0.08)',
    border: '1px solid rgba(245,158,11,0.25)',
    borderRadius: 4,
    padding: '6px 10px',
  },
}
