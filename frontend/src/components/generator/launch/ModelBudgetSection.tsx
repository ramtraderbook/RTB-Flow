import DecimalInput from './DecimalInput'
import { supportsLLMCritic } from '../../../hooks/useGenerator'
import HelpPopover from '../HelpPopover'

export default function ModelBudgetSection({ count, llm, setLLMConfig, llmLoadingProviders, llmLoadingModels, llmProviders, modelsForProvider, S }: any) {
  return <section className="gen-form-section" aria-label="04 / Modelo y presupuesto">
    <p className="gen-section-eyebrow">04 / Modelo y presupuesto</p><h2 className="gen-section-title">Recursos de búsqueda <span className="gen-group-count">{count}</span></h2>
      {/* Provider + Model */}
      <div style={S.section}>MODELO LLM <HelpPopover label="Ayuda: Fallback del modelo"><p>Ante falta de créditos de OpenCode Zen, el fallback usa OpenAI gpt-6.1-sol.</p></HelpPopover></div>
      <div style={S.row}>
        <div style={S.col}>
          <label id="llm-model-provider-label" style={S.label}>PROVIDER</label>
          <select aria-labelledby="llm-model-provider-label"
            style={S.select}
            aria-label="Proveedor LLM"
            value={llm.provider}
            onChange={(e) => setLLMConfig({ provider: e.target.value, model: null,
              ...(!supportsLLMCritic(e.target.value) ? { critic_llm: false } : {}) })}
            disabled={llmLoadingProviders}
          >
            {llmLoadingProviders && <option value="">Cargando...</option>}
            {llmProviders.length === 0 && !llmLoadingProviders && (
              <>
                <option value="opencode_zen">opencode_zen</option>
                <option value="openai">openai</option>
              </>
            )}
            {llmProviders.map((p) => (
              <option key={p} value={p}>{p}</option>
            ))}
          </select>
        </div>
        <div style={S.col}>
          <label id="llm-model-model-label" style={S.label}>MODEL</label>
          <select aria-labelledby="llm-model-model-label"
            style={S.select}
            aria-label="Modelo LLM"
            value={llm.model || ''}
            onChange={(e) => setLLMConfig({ model: e.target.value || null })}
            disabled={llmLoadingModels}
          >
            <option value="">{llmLoadingModels ? 'Cargando...' : '— default —'}</option>
            {modelsForProvider.map((m) => (
              <option key={m} value={m}>{m}</option>
            ))}
          </select>
        </div>
      </div>

    <p>Fallback: OpenAI gpt-6.1-sol.</p>
    <div style={S.row}>
        <div style={S.col}>
          <label id="llm-model-max-budget-usd-label" style={S.label}>MAX BUDGET USD</label>
          <DecimalInput aria-labelledby="llm-model-max-budget-usd-label"
             step={0.5} min={0.1}
            style={S.input}
            title="Límite de gasto en API del LLM para este run (en USD). El run se detiene si se supera este costo estimado. Más alto = más iteraciones posibles. Ejemplo: 2.0 USD alcanza para ~40–80 iteraciones con Claude Haiku."
            value={llm.max_budget_usd}
            onChange={(e) => setLLMConfig({ max_budget_usd: +e.target.value })}
          />
        </div>
    </div>
  </section>
}
