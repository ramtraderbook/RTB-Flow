const TF_TRIGGER_OPTIONS = [
  { value: '1m', label: '1m' },
  { value: '3m', label: '3m' },
  { value: '5m', label: '5m' },
  { value: '15m', label: '15m' },
  { value: '1h', label: '1h' },
]
const TF_CONTEXT_OPTIONS = [
  { value: '1h', label: '1h' },
  { value: '4h', label: '4h' },
  { value: '1D', label: '1D' },
]

export default function ScopeSection({ llm, setLLMConfig, S, handleTriggerTF, handleContextTF }: { llm: any; setLLMConfig: any; S: Record<string, any>; handleTriggerTF: (tf: string) => void; handleContextTF: (tf: string) => void }) {
  return <section className="gen-form-section gen-llm-scope" aria-label="02 / Alcance">
    <p className="gen-section-eyebrow">02 / Alcance</p>
    <h2 className="gen-section-title">Definí el alcance</h2>
      <fieldset style={{ border: '1px solid #374151', borderRadius: 4, margin: '0 0 6px', padding: '4px 6px' }}>
        <legend>Modo de ejecución LLM</legend>
        <div className="gen-field-row" style={{ ...S.row, marginBottom: 4 }}>
        <label style={{ ...S.checkRow, minHeight: 24, gap: 8, marginBottom: 0 }}><input type="radio" name="llm_lane" style={{ width: 24, height: 24, minWidth: 24, minHeight: 24, margin: 0, flexShrink: 0 }} checked={llm.launch_lane !== 'classic'} onChange={() => setLLMConfig({ launch_lane: 'milestone' })} /> Milestone</label>
        <label style={{ ...S.checkRow, minHeight: 24, gap: 8, marginBottom: 0 }}><input type="radio" name="llm_lane" style={{ width: 24, height: 24, minWidth: 24, minHeight: 24, margin: 0, flexShrink: 0 }} checked={llm.launch_lane === 'classic'} onChange={() => setLLMConfig({ launch_lane: 'classic' })} /> Exploración clásica experimental</label>
        </div>
        <div style={{ color: '#9ca3af', lineHeight: 1.5 }}>Classic explora sin la identidad ni los gates del milestone; no constituye aprobación financiera. Los finalistas requieren Replay fresco.</div>
      </fieldset>
      <div className="gen-field-row gen-scope-fields" style={S.row}>
        <div style={S.col}>
          <div style={S.label}>DIRECCION</div>
          <div className="gen-choice-line" style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
            {['LONG', 'SHORT', 'BOTH'].map((d) => (
              <label key={d} style={{ display: 'flex', alignItems: 'center', gap: 3, cursor: 'pointer' }}>
                <input
                  type="radio"
                  name="llm_direction"
                  style={{ accentColor: d === 'LONG' ? '#22c55e' : d === 'SHORT' ? '#ef4444' : '#3b82f6', cursor: 'pointer' }}
                  checked={llm.direction === d}
                  onChange={() => setLLMConfig({ direction: d })}
                />
                <span style={{
                  color: llm.direction === d
                    ? (d === 'LONG' ? '#4ade80' : d === 'SHORT' ? '#f87171' : '#93c5fd')
                    : '#A7B3D0',
                  fontSize: 11,
                }}>
                  {d}
                </span>
              </label>
            ))}
          </div>
        </div>
        <div style={S.col}>
          <div style={S.label}>MODO BACKTEST</div>
          <div>Cribado Nautilus (precise)</div>
        </div>
      </div>

      {/* Trigger TFs */}
      <div className="gen-field-row" style={S.row}>
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={S.label}>TIMEFRAMES TRIGGER</div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
          {TF_TRIGGER_OPTIONS.map(({ value, label }) => (
            <button
              key={value}
              className="gen-choice-chip"
              aria-pressed={llm.trigger_timeframes.includes(value)}
              style={S.chip(llm.trigger_timeframes.includes(value), '#34d399')}
              onClick={() => handleTriggerTF(value)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* Context TFs */}
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={S.label}>TIMEFRAMES CONTEXTO</div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
          {TF_CONTEXT_OPTIONS.map(({ value, label }) => (
            <button
              key={value}
              className="gen-choice-chip"
              aria-pressed={llm.context_timeframes.includes(value)}
              style={S.chip(llm.context_timeframes.includes(value), '#a78bfa')}
              onClick={() => handleContextTF(value)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>
      </div>

  </section>
}
