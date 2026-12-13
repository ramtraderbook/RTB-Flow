import { formatNumber } from '../../utils/format'
import HelpPopover from './HelpPopover'

const STAGE_LABELS: Record<string, string> = {
  llm_response: 'Respuesta LLM', abstention: 'Abstención', parse: 'Parse YAML', validation: 'Validación',
  backtest: 'Backtest', screening: 'Cribado',
}
const RULE_LABELS: Record<string, string> = {
  min_trades: 'Mínimo de trades', max_trades: 'Máximo de trades',
  active_buckets: 'Cobertura temporal', financial_prefilter: 'Prefiltro financiero (aprox.)',
}

const cell = { padding: '2px 8px', fontSize: 11 }

/** Per-stage funnel of a classic LLM run, read-only. */
export default function LLMFunnel({ funnel }: { funnel?: any }) {
  if (!funnel || !Array.isArray(funnel.stages)) return null
  const rules = Object.entries(funnel.by_screening_rule || {})
  const extras = [
    funnel.in_progress ? `en curso: ${funnel.in_progress}` : '',
    funnel.skipped ? `omitidas: ${funnel.skipped}` : '',
    funnel.unclassified ? `sin clasificar: ${funnel.unclassified}` : '',
  ].filter(Boolean)
  const screening = funnel.stages.find((s: any) => s.stage === 'screening')
  const primaryStages = funnel.stages.filter((s: any) => s.stage !== 'abstention')
  const first = primaryStages[0]?.entered
  return (
    <section aria-label="Embudo de iteraciones" className="bg-panel"
      style={{ border: '1px solid var(--color-border-row)', borderRadius: 10, padding: '8px 12px', fontFamily: 'monospace', color: 'var(--color-text)' }}>
      <div style={{ color: 'var(--color-text-secondary)', fontSize: 11, marginBottom: 4 }}>
        Embudo de iteraciones <HelpPopover label="Ayuda: Embudo de iteraciones"><span>Barra: % de entradas de la primera etapa principal</span><div>Etapas principales: sin abstención. Base inicial ausente o ≤ 0: barra 0; entradas ausentes: barra 0; barra limitada a 0–100%. Primera etapa, abstención, entradas ausentes o base anterior ausente o ≤ 0: —.</div></HelpPopover> · <span>Barra: % de la primera etapa</span> · <span>% sobre etapa anterior</span>
      </div>
      <table style={{ borderCollapse: 'collapse' }}>
        <tbody>
          {funnel.stages.map((s: any) => (
            <tr key={s.stage}>
              <th scope="row" style={{ ...cell, textAlign: 'left', color: '#94a3b8', fontWeight: 'normal' }}>
                {STAGE_LABELS[s.stage] || s.stage}
              </th>
              <td style={cell}>{s.entered} entran</td>
              <td style={{ ...cell, minWidth: 75 }}><div style={{ background: 'var(--color-border)', height: 5 }}><div data-funnel-bar style={{ height: '100%', background: 'var(--color-focus-ring)', width: `${typeof first === 'number' && first > 0 && typeof s.entered === 'number' ? Math.min(100, Math.max(0, s.entered / first * 100)) : 0}%` }} /></div></td>
              <td style={cell}>{s.stage !== 'abstention' && primaryStages.indexOf(s) > 0 && primaryStages[primaryStages.indexOf(s) - 1].entered > 0 && typeof s.entered === 'number' ? `${formatNumber(s.entered / primaryStages[primaryStages.indexOf(s) - 1].entered * 100, 1)}%` : '—'}</td>
              <td style={{ ...cell, color: 'var(--color-text-secondary)' }}>{s.rejected} rechazadas</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div style={{ fontSize: 11, marginTop: 4 }}>
        <span style={{ color: '#22c55e' }}>Candidatas: {funnel.candidates}</span>
        {extras.length > 0 && <span style={{ color: '#94a3b8' }}> · {extras.join(' · ')}</span>}
      </div>
      {(rules.length > 0 || typeof screening?.rejected === 'number') && (
        <div style={{ fontSize: 11, color: '#f59e0b', marginTop: 2 }}>
          Rechazos del Cribado: {typeof screening?.rejected === 'number' && `Total: ${screening.rejected} · `}{rules.map(([rule, count]) => `${RULE_LABELS[rule] || rule}: ${count}`).join(' · ')}
        </div>
      )}
    </section>
  )
}
