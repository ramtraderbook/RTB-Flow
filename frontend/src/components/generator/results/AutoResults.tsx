import { useGeneratorStore } from '../../../hooks/useGenerator'
import ResultsTable from '../ResultsTable'
import ResultsSummary from './ResultsSummary'

export default function AutoResults() {
  const status = useGeneratorStore(s => s.status)
  const progress = useGeneratorStore(s => s.progress)
  return <div className="gen-results-layout">
    <ResultsSummary mode="auto" status={status} run={progress} />
    <div className="gen-auto-results-table"><ResultsTable /></div>
  </div>
}
