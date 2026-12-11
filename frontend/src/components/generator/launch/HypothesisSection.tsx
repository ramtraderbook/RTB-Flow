import { STRATEGY_BRIEF_MAX_LENGTH } from '../../../hooks/useGenerator'
import BriefPresets from './BriefPresets'
export default function HypothesisSection({ strategyBrief, setLLMConfig, S }: { strategyBrief: string; setLLMConfig: any; S: Record<string, any> }) {
  return <section className="gen-form-section gen-llm-hypothesis" aria-label="01 / Hipótesis">
    <p className="gen-section-eyebrow">01 / Hipótesis</p>
    <h2 className="gen-section-title">¿Qué querés explorar?</h2>
      <div className="gen-hypothesis-grid">
        <label htmlFor="llm-strategy-brief" style={{ ...S.label, display: 'block' }}>
          Brief de estrategia
        </label>
        <textarea
          id="llm-strategy-brief"
          required
          maxLength={STRATEGY_BRIEF_MAX_LENGTH}
          rows={3}
          style={{ ...S.input, resize: 'vertical', lineHeight: 1.35 }}
          value={strategyBrief}
          onChange={(e) => setLLMConfig({ strategy_brief: e.target.value })}
          placeholder="Describí la hipótesis de trading, el setup, la confirmación y las restricciones que el LLM debe explorar."
        />
        <div className="gen-brief-count" style={{ color: '#A7B3D0', fontSize: 12, marginTop: 2, textAlign: 'right' }}>
          {strategyBrief.length}/{STRATEGY_BRIEF_MAX_LENGTH}
        </div>
        <BriefPresets onSelect={(brief) => setLLMConfig({ strategy_brief: brief })} />
      </div>
  </section>
}
