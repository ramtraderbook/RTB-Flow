const STAGE_LABELS: Record<string, string> = {
  llm_response: 'Respuesta LLM', parse: 'Parse YAML', validation: 'Validación',
  duplicate: 'Duplicadas', backtest: 'Backtest', screening: 'Cribado',
}
const RULE_LABELS: Record<string, string> = {
  min_trades: 'Mínimo de trades', max_trades: 'Máximo de trades',
  active_buckets: 'Cobertura temporal', financial_prefilter: 'Prefiltro financiero (aprox.)',
}

const cell = { padding: '2px 8px', fontSize: 12, fontVariantNumeric: 'tabular-nums' as const }

function passLabel(value: unknown): string {
  return typeof value === 'number' && Number.isFinite(value) ? String(value) : 'desconocido'
}

/** Per-stage funnel of a classic LLM run, read-only. */
export default function LLMFunnel({ funnel }: { funnel?: any }) {
  if (!funnel || !Array.isArray(funnel.stages)) return null
  const rules = Object.entries(funnel.by_screening_rule || {})
  const extras = [
    funnel.in_progress ? `en curso: ${funnel.in_progress}` : '',
    funnel.skipped ? `omitidas: ${funnel.skipped}` : '',
    funnel.unclassified ? `sin clasificar: ${funnel.unclassified}` : '',
  ].filter(Boolean)
  return (
    <section aria-label="Embudo de iteraciones" className="bg-panel"
      style={{ border: '1px solid #1f2937', borderRadius: 6, padding: '8px 12px', fontFamily: 'monospace', color: '#e2e8f0' }}>
      <div style={{ color: '#94a3b8', fontSize: 12, letterSpacing: '0.05em', marginBottom: 4 }}>EMBUDO</div>
      <table style={{ borderCollapse: 'collapse' }}>
        <tbody>
          {funnel.stages.map((s: any, index: number) => (
            <tr key={`${String(s.stage)}-${index}`}>
              <th scope="row" style={{ ...cell, textAlign: 'left', color: '#94a3b8', fontWeight: 'normal' }}>
                {STAGE_LABELS[s.stage] || s.stage}
              </th>
              <td style={cell}>{s.entered} entran</td>
              <td style={{ ...cell, color: s.rejected ? '#ef4444' : '#94a3b8' }}>{s.rejected} rechazadas</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div style={{ fontSize: 12, marginTop: 4 }}>
        <span style={{ color: '#22c55e', fontVariantNumeric: 'tabular-nums' }}>Candidatas: {passLabel(funnel.candidates)}</span>
        <span style={{ color: '#94a3b8' }}> · pases de Cribado, no aprobaciones</span>
        {extras.length > 0 && <span style={{ color: '#94a3b8' }}> · {extras.join(' · ')}</span>}
      </div>
      {rules.length > 0 && (
        <div style={{ fontSize: 12, color: '#f59e0b', marginTop: 2 }}>
          Rechazos del Cribado: {rules.map(([rule, count]) => `${RULE_LABELS[rule] || rule}: ${count}`).join(' · ')}
        </div>
      )}
    </section>
  )
}
