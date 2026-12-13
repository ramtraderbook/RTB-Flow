import { useGeneratorStore } from '../../../hooks/useGenerator'
import ResultsTable from '../ResultsTable'
import ResultsSummary from './ResultsSummary'
import './AutoResults.css'

export default function AutoResults() {
  const status = useGeneratorStore(s => s.status)
  const progress = useGeneratorStore(s => s.progress)
  const selectedRunId = useGeneratorStore(s => s.selectedRunId)
  const runId = useGeneratorStore(s => s.runId)
  const id = selectedRunId ?? runId
  const run = progress && (!id || progress.run_id === id || (!progress.run_id && runId === id)) ? { ...progress, run_id: id ?? progress.run_id } : { run_id: id }
  return <div className="gen-results-layout auto-results-layout">
    <ResultsSummary mode="auto" status={status} run={run} />
    <div className="gen-auto-results-table"><ResultsTable /></div>
  </div>
}
