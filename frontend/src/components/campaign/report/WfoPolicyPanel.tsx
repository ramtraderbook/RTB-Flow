import { formatNumber } from '../../../utils/formatNumber'
import { tfColor } from '../../../utils/colors'
import { redactReservedWindowKeys } from '../reservedWindowGuard'

const display = (value: unknown) => typeof value === 'string' ? redactReservedWindowKeys(value).value : typeof value === 'number' && Number.isFinite(value) ? formatNumber(value, 0) : 'No disponible'

export default function WfoPolicyPanel({ policy }: { policy?: Record<string, unknown> | null }) {
  const tf = typeof policy?.timeframe === 'string' ? policy.timeframe : ''
  const digest = typeof policy?.seal_sha256 === 'string' ? policy.seal_sha256 : ''
  return <section id="report-wfo-policy"><h2>Política WFO</h2>
    {!policy ? <p>No disponible</p> : policy.status === 'unsealed_legacy' ? <p>Legacy unsealed</p> : <dl className="report-kpis" style={{ gridTemplateColumns: 'repeat(auto-fit, minmax(150px, 1fr))' }}>
      <div><dt>Versión</dt><dd>{display(policy.version)}</dd></div>
      <div><dt>Timeframe</dt><dd><span style={{ color: tfColor(tf) }}>{display(policy.timeframe)}</span></dd></div>
      {([['Modo','mode'], ['Folds','n_folds'], ['Train días','is_days'], ['Forward días','oos_days'], ['Purga','purge'], ['Embargo','embargo'], ['Desde','usable_from'], ['Hasta','usable_to'], ['Razón fallback','reason'], ['Razón override','override_reason']] as const).map(([label, key]) => <div key={key}><dt>{label}</dt><dd>{display(policy[key])}</dd></div>)}
      <div><dt>Fallback</dt><dd>{typeof policy.fallback === 'boolean' ? (policy.fallback ? 'Sí' : 'No') : 'No disponible'}</dd></div>
      <div><dt>Sello SHA256</dt><dd className="font-mono" style={{ fontFamily: 'monospace' }}>{digest ? digest.slice(0, 12) : 'No disponible'}</dd></div>
    </dl>}
    <p>Solo lectura; no constituye aprobación.</p>
  </section>
}
