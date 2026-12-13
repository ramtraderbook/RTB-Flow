import HelpPopover from '../HelpPopover'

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
  return <section className="gen-form-section" aria-label="02 / Alcance">
    <p className="gen-section-eyebrow">02 / Alcance</p>
    <h2 className="gen-section-title">Definí el alcance</h2>
      <fieldset className="gen-lane" style={{ border: '1px solid var(--raised)', borderRadius: 4, margin: '0 0 8px', padding: 6 }}>
        <legend>Modo de ejecución LLM <HelpPopover label="Ayuda: Modo de ejecución LLM"><div style={{ color: '#9ca3af', lineHeight: 1.5 }}>Classic explora sin la identidad ni los gates del milestone; no constituye aprobación financiera. Los finalistas requieren Replay fresco.</div></HelpPopover></legend>
        <label style={S.checkRow}><input type="radio" name="llm_lane" checked={llm.launch_lane !== 'classic'} onChange={() => setLLMConfig({ launch_lane: 'milestone' })} /> Milestone</label>
        <label style={S.checkRow}><input type="radio" name="llm_lane" checked={llm.launch_lane === 'classic'} onChange={() => setLLMConfig({ launch_lane: 'classic' })} /> Exploración clásica experimental</label>
        <div style={{ color: 'var(--secondary)', lineHeight: 1.5 }}>Classic no es aprobación financiera; finalistas requieren Replay fresco.</div>
      </fieldset>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>DIRECCION</div>
          <div style={{ display: 'flex', gap: 6 }}>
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
                    : 'var(--secondary)',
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
      <div style={{ marginBottom: 8 }}>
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
      <div style={{ marginBottom: 8 }}>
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

  </section>
}
