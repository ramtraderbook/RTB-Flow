import { useId } from 'react'
import { formatNumber } from '../../utils/format'
import type { LimitEntryMetrics, LimitExecutionMetrics, LimitFillRule, MakerFillMetrics, MakerLeg } from './nautilusApi'
import { LIMIT_FILL_RULE_OPTIONS } from './nautilusHelp'

const ENTRY_COUNTERS: [keyof LimitEntryMetrics, string][] = [
  ['submitted', 'Enviadas'],
  ['filled', 'Con fill'],
  ['partially_filled', 'Con fill parcial'],
  ['cancelled_on_timeout', 'Canceladas por timeout'],
  ['post_only_rejected', 'Rechazos post-only'],
  ['invalid_stop_rejected', 'Stop inválido'],
  ['invalid_price_rejected', 'Precio inválido'],
  ['timeout_overflow_rejected', 'Timeout fuera de rango'],
]

const LEGS: [MakerLeg, string][] = [
  ['entry', 'Entrada'], ['tp', 'TP'], ['sl', 'SL'], ['other_exit', 'Otras salidas'],
]

const cell = { padding: '4px 6px', borderBottom: '1px solid var(--color-border-row)' }

function LiquidityRow({ label, fills }: { label: string; fills?: MakerFillMetrics }) {
  return (
    <tr>
      <th scope="row" style={{ ...cell, textAlign: 'left', fontWeight: 'normal' }}>{label}</th>
      <td style={cell}>{formatNumber(fills?.maker_fill_count, 0)}</td>
      <td style={cell}>{formatNumber(fills?.taker_fill_count, 0)}</td>
      <td style={cell}>{formatNumber(fills?.maker_fees, 4)}</td>
      <td style={cell}>{formatNumber(fills?.taker_fees, 4)}</td>
    </tr>
  )
}

export default function MakerExecutionPanel({ rule, requestedRule, entry, execution }: {
  rule?: LimitFillRule
  requestedRule?: LimitFillRule
  entry?: LimitEntryMetrics
  execution?: LimitExecutionMetrics
}) {
  const heading = useId()
  const applied = rule && LIMIT_FILL_RULE_OPTIONS[rule]?.label
  const requested = requestedRule && LIMIT_FILL_RULE_OPTIONS[requestedRule]?.label
  const ruleDetails = (
    <dl style={{ display: 'flex', flexWrap: 'wrap', gap: '4px 16px', margin: 0 }}>
      {applied && <div><dt>Regla aplicada</dt><dd style={{ margin: 0 }}>{applied}</dd></div>}
      {requested && (
        <div><dt>Regla solicitada</dt><dd style={{ margin: 0 }}>{requested}{!applied && ' — no aplicada'}</dd></div>
      )}
    </dl>
  )
  if (!entry && !execution) {
    return applied || requested
      ? <div style={{ color: 'var(--color-text-secondary)', fontSize: 11, marginTop: 8 }}>{ruleDetails}</div>
      : null
  }

  return (
    <section aria-labelledby={heading} style={{
      padding: '8px 10px', marginTop: 10, border: '1px solid var(--color-border)', borderRadius: 6,
      background: 'var(--color-panel)', color: 'var(--color-text)', fontFamily: 'var(--font-mono)', fontSize: 11,
    }}>
      <h3 id={heading} style={{ fontSize: 12, margin: '0 0 6px' }}>Ejecución maker</h3>
      {ruleDetails}
      {(entry || execution?.tp_post_only_fallbacks != null) && (
        <dl style={{ display: 'flex', flexWrap: 'wrap', gap: '6px 12px', margin: '8px 0' }}>
          {entry && ENTRY_COUNTERS.map(([key, label]) => (
            <div key={key}>
              <dt style={{ color: 'var(--color-text-secondary)' }}>{label}</dt>
              <dd style={{ margin: 0 }}>{formatNumber(entry[key], 0)}</dd>
            </div>
          ))}
          {execution?.tp_post_only_fallbacks != null && (
            <div>
              <dt style={{ color: 'var(--color-text-secondary)' }}>Reenvíos de TP tras rechazo post-only</dt>
              <dd style={{ margin: 0 }}>{formatNumber(execution.tp_post_only_fallbacks, 0)}</dd>
            </div>
          )}
        </dl>
      )}
      {execution && (
        <div style={{ overflowX: 'auto', marginTop: 6 }}>
          <table aria-label="Fills y comisiones por pata" style={{ width: '100%', borderCollapse: 'collapse', textAlign: 'right' }}>
            <thead style={{ color: 'var(--color-text-secondary)' }}>
              <tr>
                <th scope="col" style={{ ...cell, textAlign: 'left' }}>Pata</th>
                <th scope="col" style={cell}>Fills maker</th>
                <th scope="col" style={cell}>Fills taker</th>
                <th scope="col" style={cell}>Maker (USDT)</th>
                <th scope="col" style={cell}>Taker (USDT)</th>
              </tr>
            </thead>
            <tbody>
              <LiquidityRow label="Total" fills={execution} />
              {execution.by_leg && LEGS.map(([leg, label]) => (
                <LiquidityRow key={leg} label={label} fills={execution.by_leg?.[leg]} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  )
}
