import { formatNumber } from '../../../utils/formatNumber'
import { redactReservedWindowKeys } from '../reservedWindowGuard'

const colors: Record<string, string> = { '5m': '#34d399', '15m': '#22d3ee', '1h': '#60a5fa', '4h': '#a78bfa', '1D': '#fb923c' }
const display = (value: unknown) => typeof value === 'string' ? redactReservedWindowKeys(value).value : typeof value === 'number' && Number.isFinite(value) ? formatNumber(value, 0) : 'No disponible'

export default function WfoPolicyPanel({ policy }: { policy?: Record<string, unknown> | null }) {
  const tf = typeof policy?.timeframe === 'string' ? policy.timeframe : ''
  const digest = typeof policy?.seal_sha256 === 'string' ? policy.seal_sha256 : ''
  return <section id="report-wfo-policy"><h2>Política WFO</h2>
    {!policy ? <p>No disponible</p> : policy.status === 'unsealed_legacy' ? <p>Legacy unsealed</p> : <dl>
      <dt>Versión</dt><dd>{display(policy.version)}</dd>
      <dt>Timeframe</dt><dd><span style={{ color: colors[tf] || '#94a3b8' }}>{display(policy.timeframe)}</span></dd>
      {([['Modo','mode'], ['Folds','n_folds'], ['Train días','is_days'], ['Forward días','oos_days'], ['Purga','purge'], ['Embargo','embargo'], ['Desde','usable_from'], ['Hasta','usable_to'], ['Razón fallback','reason'], ['Razón override','override_reason']] as const).map(([label, key]) => <div key={key}><dt>{label}</dt><dd>{display(policy[key])}</dd></div>)}
      <dt>Fallback</dt><dd>{typeof policy.fallback === 'boolean' ? (policy.fallback ? 'Sí' : 'No') : 'No disponible'}</dd>
      <dt>Sello SHA256</dt><dd>{digest ? digest.slice(0, 12) : 'No disponible'}</dd>
    </dl>}
    <p>Solo lectura; no constituye aprobación.</p>
  </section>
}
