import { STRATEGY_BRIEF_MAX_LENGTH } from '../../../hooks/useGenerator'
import BriefPresets from './BriefPresets'
export default function HypothesisSection({ strategyBrief, setLLMConfig, S }: { strategyBrief: string; setLLMConfig: any; S: Record<string, any> }) {
  return <section className="gen-form-section" aria-label="01 / Hipótesis">
    <p className="gen-section-eyebrow">01 / Hipótesis</p>
    <h2 className="gen-section-title">¿Qué querés explorar?</h2>
      <div style={{ marginBottom: 8 }}>
        <label htmlFor="llm-strategy-brief" style={{ ...S.label, display: 'block' }}>
          STRATEGY BRIEF
        </label>
        <textarea
          id="llm-strategy-brief"
          required
          maxLength={STRATEGY_BRIEF_MAX_LENGTH}
          rows={4}
          style={{ ...S.input, resize: 'vertical', lineHeight: 1.4 }}
          value={strategyBrief}
          onChange={(e) => setLLMConfig({ strategy_brief: e.target.value })}
          placeholder="Describe the trading hypothesis, setup, confirmation, and constraints the LLM should explore."
        />
        <div style={{ color: 'var(--secondary)', fontSize: 11, marginTop: 2, textAlign: 'right' }}>
          {strategyBrief.length}/{STRATEGY_BRIEF_MAX_LENGTH}
        </div>
        <BriefPresets onSelect={(brief) => setLLMConfig({ strategy_brief: brief })} />
      </div>
  </section>
}
