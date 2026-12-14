import { useGeneratorStore } from '../../../hooks/useGenerator'
import ResultsTable from '../ResultsTable'
import ResultsSummary from './ResultsSummary'
import { totalRejections } from '../minNotional'
import './AutoResults.css'

export default function AutoResults() {
  const status = useGeneratorStore(s => s.status)
  const allResults = useGeneratorStore(s => s.allResults)
  const progress = useGeneratorStore(s => s.progress)
  const selectedRunId = useGeneratorStore(s => s.selectedRunId)
  const runId = useGeneratorStore(s => s.runId)
  const history = useGeneratorStore(s => s.runHistory)
  const id = selectedRunId ?? runId
  const active = ['started', 'generating', 'backtesting', 'paused'].includes(status)
  const useHistory = Boolean(selectedRunId && (!active || selectedRunId !== runId))
  const historical = useHistory ? history?.find((r: any) => r.run_id === selectedRunId) : null
  const terminalProgress = useHistory && !historical && selectedRunId === runId &&
    progress?.run_id === selectedRunId && progress?.status === status &&
    ['completed', 'stopped', 'failed', 'error', 'interrupted'].includes(status)
  const selectedStatus = useHistory ? historical?.status ?? (terminalProgress ? status : undefined) : status
  const run = useHistory && !terminalProgress
    ? { ...historical, run_id: id }
    : progress && (!id || progress.run_id === id || (!progress.run_id && runId === id)) ? { ...progress, run_id: id ?? progress.run_id } : { run_id: id }
  return <div className="gen-results-layout auto-results-layout">
    <ResultsSummary mode="auto" status={selectedStatus} run={run} rejectionTotal={totalRejections(allResults)} />
    <div className="gen-auto-results-table"><ResultsTable /></div>
  </div>
}
