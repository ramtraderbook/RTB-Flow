import { useState, useEffect } from 'react'
import { STRATEGY_BRIEF_MAX_LENGTH, supportsLLMCritic, useGeneratorStore } from '../../hooks/useGenerator'
import { playGeneratorDoneSound, primeGeneratorDoneSound } from '../../utils/generatorSound'
import { clampRangePair } from '../../utils/rangeHelpers'
import { ScreeningGateControls, LLMLaunchPreflight } from './LaunchReadiness'

// ── Estilos ───────────────────────────────────────────────────────────────────
const S: Record<string, any> = {
  wrap: {
    border: '1px solid #1f2937',
    borderRadius: 8,
    padding: '12px 14px',
    fontFamily: 'monospace',
    fontSize: 12,
    color: '#e5e7eb',
  },
  title: { fontWeight: 'bold', color: '#f9fafb', fontSize: 13, marginBottom: 10 },
  label: { color: '#6b7280', marginBottom: 3, fontSize: 11 },
  input: {
    background: '#0f172a',
    border: '1px solid #374151',
    borderRadius: 4,
    color: '#e5e7eb',
    padding: '4px 8px',
    fontFamily: 'monospace',
    fontSize: 12,
    outline: 'none',
    width: '100%',
  },
  select: {
    background: '#0f172a',
    border: '1px solid #374151',
    borderRadius: 4,
    color: '#e5e7eb',
    padding: '4px 8px',
    fontFamily: 'monospace',
    fontSize: 12,
    outline: 'none',
    cursor: 'pointer',
    width: '100%',
  },
  row: { display: 'flex', gap: 8, marginBottom: 8, flexWrap: 'wrap' },
  col: { flex: 1, minWidth: 80 },
  section: {
    marginTop: 10,
    marginBottom: 6,
    color: '#9ca3af',
    fontSize: 11,
    borderBottom: '1px solid #1f2937',
    paddingBottom: 3,
    letterSpacing: '0.06em',
  },
  tab: (active) => ({
    padding: '5px 14px',
    borderRadius: '4px 4px 0 0',
    background: active ? '#1e293b' : 'transparent',
    color: active ? '#f9fafb' : '#6b7280',
    fontFamily: 'monospace',
    fontSize: 11,
    fontWeight: active ? 'bold' : 'normal',
    border: 'none',
    cursor: 'pointer',
    letterSpacing: '0.06em',
  }),
  chip: (active, color) => ({
    padding: '2px 8px',
    borderRadius: 4,
    border: `1px solid ${active ? (color || '#3b82f6') : '#374151'}`,
    background: active ? `${color || '#3b82f6'}22` : 'transparent',
    color: active ? (color || '#93c5fd') : '#6b7280',
    fontFamily: 'monospace',
    fontSize: 10,
    cursor: 'pointer',
    userSelect: 'none',
    whiteSpace: 'nowrap',
  }),
  toggle: (on) => ({
    width: 32,
    height: 16,
    borderRadius: 8,
    background: on ? '#22c55e' : '#374151',
    position: 'relative',
    cursor: 'pointer',
    transition: 'background 0.2s',
    flexShrink: 0,
  }),
  toggleThumb: (on) => ({
    width: 12,
    height: 12,
    borderRadius: '50%',
    background: '#fff',
    position: 'absolute',
    top: 2,
    left: on ? 18 : 2,
    transition: 'left 0.2s',
  }),
  btnRun: (disabled) => ({
    background: disabled ? '#1f2937' : '#2563eb',
    color: disabled ? '#4b5563' : '#fff',
    border: 'none',
    borderRadius: 6,
    padding: '8px 20px',
    fontFamily: 'monospace',
    fontSize: 13,
    fontWeight: 'bold',
    cursor: disabled ? 'not-allowed' : 'pointer',
    width: '100%',
    marginTop: 6,
    letterSpacing: '0.05em',
  }),
  btnStop: {
    background: '#7f1d1d',
    color: '#fca5a5',
    border: '1px solid #ef4444',
    borderRadius: 6,
    padding: '7px 20px',
    fontFamily: 'monospace',
    fontSize: 12,
    fontWeight: 'bold',
    cursor: 'pointer',
    width: '100%',
    marginTop: 6,
    letterSpacing: '0.05em',
  },
  textarea: {
    background: '#0f172a',
    border: '1px solid #374151',
    borderRadius: 4,
    color: '#e5e7eb',
    padding: '8px',
    fontFamily: 'monospace',
    fontSize: 11,
    outline: 'none',
    width: '100%',
    resize: 'vertical',
    lineHeight: 1.6,
    tabSize: 2,
  },
  checkRow: { display: 'flex', alignItems: 'center', gap: 6, marginBottom: 4 },
  checkBox: {
    width: 13,
    height: 13,
    cursor: 'pointer',
    accentColor: '#3b82f6',
  },
  checkBoxEmerald: {
    width: 13,
    height: 13,
    cursor: 'pointer',
    accentColor: '#34d399',
  },
  yamlError: {
    background: '#1c1917',
    border: '1px solid #7f1d1d',
    borderRadius: 4,
    padding: '6px 10px',
    color: '#fca5a5',
    fontSize: 11,
    marginTop: 4,
  },
}

// ── Chips multi-select ────────────────────────────────────────────────────────

function ChipSelect({ options, value, onChange, color }: { options: any[]; value: any[]; onChange: any; color?: any }) {
  return (
    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
      {options.map((opt: any) => {
        const isActive = value.includes(opt.value)
        return (
          <button
            key={opt.value}
            style={S.chip(isActive, color)}
            onClick={() => {
              if (isActive) {
                if (value.length === 1) return // al menos 1
                onChange(value.filter((v: any) => v !== opt.value))
              } else {
                onChange([...value, opt.value])
              }
            }}
          >
            {opt.label}
          </button>
        )
      })}
    </div>
  )
}

// ── Toggle ────────────────────────────────────────────────────────────────────

function Toggle({ value, onChange }: { value?: any; onChange: any }) {
  return (
    <div style={S.toggle(value)} onClick={() => onChange(!value)}>
      <div style={S.toggleThumb(value)} />
    </div>
  )
}

function SoundNotificationControl({ enabled, onChange }: { enabled?: any; onChange: any }) {
  return (
    <div
      style={{
        background: '#0f172a',
        border: `1px solid ${enabled ? '#22c55e' : '#374151'}`,
        borderRadius: 6,
        padding: '8px 10px',
        marginBottom: 8,
      }}
      title="Reproduce un aviso sonoro cuando termina un run AUTO, MANUAL o LLM."
    >
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 10 }}>
        <div>
          <div style={{ color: enabled ? '#4ade80' : '#9ca3af', fontSize: 11, fontWeight: 'bold', letterSpacing: '0.04em' }}>
            NOTIFICACION SONORA: {enabled ? 'ON' : 'OFF'}
          </div>
          <div style={{ color: '#6b7280', fontSize: 10, marginTop: 2 }}>
            Aviso al terminar AUTO, MANUAL o LLM
          </div>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <button
            type="button"
            style={{
              background: 'transparent',
              border: '1px solid #374151',
              borderRadius: 4,
              color: '#9ca3af',
              padding: '2px 8px',
              fontFamily: 'monospace',
              fontSize: 10,
              cursor: 'pointer',
            }}
            onClick={() => {
              primeGeneratorDoneSound()
              playGeneratorDoneSound()
            }}
          >
            PROBAR
          </button>
          <Toggle
            value={enabled}
            onChange={(v) => {
              if (v) primeGeneratorDoneSound()
              onChange(v)
            }}
          />
        </div>
      </div>
    </div>
  )
}

// ── Manual launcher (removed) ─────────────────────────────────────────────────
// The MANUAL launcher tab was removed from /generator (discovery = AUTO + LLM).
// The YAML editor, overrides UI, and YAML patch/validation helpers that only
// supported launching manual runs were deleted along with it. Historical manual
// runs (id prefix `gen_manual_`) still render via ProgressPanel/ResultsTable.

// ── Opciones ──────────────────────────────────────────────────────────────────

const TF_OPTIONS = [
  { value: '1m', label: '1m' },
  { value: '3m', label: '3m' },
  { value: '5m', label: '5m' },
  { value: '15m', label: '15m' },
  { value: '1h', label: '1h' },
  { value: '4h', label: '4h' },
]

const MM_OPTIONS = [
  { value: 'TRENDING_BULLISH', label: 'BULL' },
  { value: 'TRENDING_BEARISH', label: 'BEAR' },
  { value: 'RANGE', label: 'RANGE' },
  { value: 'TRANSITION', label: 'TRANS' },
]

// ── LLM Config Section ────────────────────────────────────────────────────────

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
const LLM_MODULE_OPTIONS = [
  { value: 'orderflow', label: 'Order Flow' },
  { value: 'general', label: 'General' },
  { value: 'technical', label: 'Técnicos (RSI, MACD, ATR…)' },
]

function LLMConfigSection() {
  const llm = useGeneratorStore((s) => s.config.llm)
  const strategyBrief = typeof llm.strategy_brief === 'string' ? llm.strategy_brief : ''
  const setLLMConfig = useGeneratorStore((s) => s.setLLMConfig)
  const llmProviders = useGeneratorStore((s) => s.llmProviders)
  const llmModels = useGeneratorStore((s) => s.llmModels)
  const llmLoadingProviders = useGeneratorStore((s) => s.llmLoadingProviders)
  const llmLoadingModels = useGeneratorStore((s) => s.llmLoadingModels)
  const loadLLMProviders = useGeneratorStore((s) => s.loadLLMProviders)
  const loadLLMModels = useGeneratorStore((s) => s.loadLLMModels)
  const config = useGeneratorStore((s) => s.config)
  const setConfig = useGeneratorStore((s) => s.setConfig)

  const exitConstraints: Record<string, any> = llm.exit_constraints || {}
  const exitRange = (key: any, fallback: any, legacyKey: any = null) => {
    const value = exitConstraints[key] ?? (legacyKey ? exitConstraints[legacyKey] : undefined)
    return Array.isArray(value) ? value : fallback
  }
  const setExitConstraints = (partial: any) => {
    setLLMConfig({ exit_constraints: { ...exitConstraints, ...partial } })
  }
  const setExitRangeValue = (key: any, index: any, rawValue: any, fallback: any, legacyKey: any = null) => {
    const current = exitRange(key, fallback, legacyKey)
    const next = clampRangePair(current, index, Number(rawValue))
    setExitConstraints({ [key]: next })
  }
  const applyRecommendedLLMDefaults = () => {
    setLLMConfig({
      max_iterations: 5,
      initial_capital: 1000,
      leverage: 1,
      exit_constraints: {
        sl_range: [0.3, 1.5],
        tp1_range: [2.0, 3.5],
        tp2_range: [3.0, 5.0],
        trailing_types: ['breakeven'],
        max_hold_range: [7200, 28800],
        tp1_close_range: [100.0, 100.0],
        exit_on_exhaustion: 'deny',
        context_invalidation: 'deny',
      },
    })
  }

  // Rango de datos disponibles
  const [dataRange, setDataRange] = useState(null)

  // Cargar providers al montar si no tenemos
  useEffect(() => {
    if (llmProviders.length === 0) loadLLMProviders()
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // Cargar rango de datos disponibles al montar
  useEffect(() => {
    fetch('/api/generator/data-range')
      .then((r) => r.json())
      .then((d) => {
        if (!d.min_date || !d.max_date) return
        setDataRange(d)
        // Resetear fechas si están fuera del rango disponible
        const from = config.date_from
        const to = config.date_to
        const updates: Record<string, any> = {}
        if (from < d.min_date || from > d.max_date) updates.date_from = d.min_date
        if (to > d.max_date || to < d.min_date) updates.date_to = d.max_date
        if (Object.keys(updates).length > 0) setConfig(updates)
      })
      .catch(() => {/* silencioso si no hay backend */})
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  // Cuando cambia provider, cargar sus modelos
  useEffect(() => {
    if (llm.provider) loadLLMModels(llm.provider)
  }, [llm.provider]) // eslint-disable-line react-hooks/exhaustive-deps

  const modelsForProvider = llmModels[llm.provider] || []

  const handleTriggerTF = (tf) => {
    const cur = llm.trigger_timeframes
    if (cur.includes(tf)) {
      if (cur.length === 1) return
      setLLMConfig({ trigger_timeframes: cur.filter((v) => v !== tf) })
    } else {
      setLLMConfig({ trigger_timeframes: [...cur, tf] })
    }
  }

  const handleContextTF = (tf) => {
    const cur = llm.context_timeframes
    if (cur.includes(tf)) {
      if (cur.length === 1) return
      setLLMConfig({ context_timeframes: cur.filter((v) => v !== tf) })
    } else {
      setLLMConfig({ context_timeframes: [...cur, tf] })
    }
  }

  const handleModule = (mod) => {
    const cur = llm.indicator_filters.modules
    if (cur.includes(mod)) {
      if (cur.length === 1) return
      setLLMConfig({ indicator_filters: { ...llm.indicator_filters, modules: cur.filter((v) => v !== mod) } })
    } else {
      setLLMConfig({ indicator_filters: { ...llm.indicator_filters, modules: [...cur, mod] } })
    }
  }

  // Arquetipos canónicos del backend (mantener sincronizado con
  // backend/generator/llm_designer/archetypes.py).
  const ARCHETYPE_OPTIONS = [
    { value: 'momentum_continuation', label: 'Momentum Continuation' },
    { value: 'mean_reversion_rejection', label: 'Mean Reversion / Rejection' },
    { value: 'breakout_confirmation', label: 'Breakout Confirmation' },
    { value: 'positioning_squeeze_continuation', label: 'Positioning Squeeze' },
  ]

  const handleArchetype = (name) => {
    const cur = Array.isArray(llm.enabled_archetypes) ? llm.enabled_archetypes : []
    // null = todos habilitados (default).
    if (cur.length === 0) {
      // Si arrancamos desde "todos", al cliquear uno pasamos a "solo ese" (modo selectivo).
      setLLMConfig({ enabled_archetypes: [name] })
      return
    }
    if (cur.includes(name)) {
      const next = cur.filter((v) => v !== name)
      // Si se vacía la lista, volvemos a null = todos.
      setLLMConfig({ enabled_archetypes: next.length > 0 ? next : null })
    } else {
      setLLMConfig({ enabled_archetypes: [...cur, name] })
    }
  }

  const archetypeIsActive = (name) => {
    const cur = Array.isArray(llm.enabled_archetypes) ? llm.enabled_archetypes : []
    // null/[] = todos habilitados → todos los chips activos.
    if (cur.length === 0) return true
    return cur.includes(name)
  }

  return (
    <div>
      <fieldset style={{ border: '1px solid #374151', borderRadius: 4, margin: '0 0 10px', padding: 8 }}>
        <legend>Modo de ejecución LLM</legend>
        <label style={S.checkRow}><input type="radio" name="llm_lane" checked={llm.launch_lane !== 'classic'} onChange={() => setLLMConfig({ launch_lane: 'milestone' })} /> Milestone</label>
        <label style={S.checkRow}><input type="radio" name="llm_lane" checked={llm.launch_lane === 'classic'} onChange={() => setLLMConfig({ launch_lane: 'classic' })} /> Exploración clásica experimental</label>
        <div style={{ color: '#9ca3af', lineHeight: 1.5 }}>Classic explora sin la identidad ni los gates del milestone; no constituye aprobación financiera. Los finalistas requieren Replay fresco.</div>
        {llm.launch_lane !== 'classic' && <label style={S.checkRow}>
          <input type="checkbox" style={S.checkBox} checked={llm.features?.system_prompt_v2_v1 === true}
            onChange={(e) => setLLMConfig({ features: { ...llm.features, system_prompt_v2_v1: e.target.checked } })} /> Prompt de sistema v2 (sin claims de rentabilidad)
        </label>}
        {llm.launch_lane === 'classic' && <div style={{ marginTop: 8 }}>
          {([
            ['exploration_progress_v1', 'Progreso exploratorio'],
            ['memory_evidence_tiers_v1', 'Memoria por evidencia'],
            ['hypothesis_planner_v1', 'Planificador de hipótesis'],
            ['structured_strategy_draft_v1', 'Borrador estructurado'],
            ['hypothesis_critic_v1', 'Crítico causal'],
            ['research_record_v1', 'Registro de investigación'],
            ['quality_dashboard_v1', 'Panel de calidad'],
            ['system_prompt_v2_v1', 'Prompt de sistema v2 (sin claims de rentabilidad)'],
          ] as const).map(([key, label]) => <label key={key} style={S.checkRow}>
            <input type="checkbox" style={S.checkBox} checked={llm.features?.[key] === true}
              onChange={(e) => setLLMConfig({
                features: { ...llm.features, [key]: e.target.checked },
                // Apagar una dependencia limpia la opción que habilitaba: no se reactiva sola.
                ...(!e.target.checked && key === 'structured_strategy_draft_v1' ? { planner_mode: 'separate' as const } : {}),
                ...(!e.target.checked && key === 'hypothesis_critic_v1' ? { critic_llm: false } : {}),
              })} /> {label}
          </label>)}
          {llm.features?.hypothesis_planner_v1 && <div style={{ color: '#9ca3af', marginTop: 4 }}>
            <label htmlFor="planner-mode">Modo del planificador</label>{' '}
              <select id="planner-mode" style={S.select} aria-describedby="planner-mode-hint" value={llm.planner_mode === 'embedded' && llm.features?.structured_strategy_draft_v1 ? 'embedded' : 'separate'}
                onChange={(e) => setLLMConfig({ planner_mode: e.target.value as 'separate' | 'embedded' })}>
                <option value="separate">separate (una llamada adicional)</option>
                <option value="embedded" disabled={!llm.features?.structured_strategy_draft_v1}>embedded (misma llamada; requiere Borrador estructurado)</option>
              </select>
            {!llm.features?.structured_strategy_draft_v1 && <div id="planner-mode-hint">embedded requiere activar «Borrador estructurado».</div>}
            <div>Planificador: {llm.planner_mode === 'embedded' && llm.features?.structured_strategy_draft_v1 ? 'embedded (ficha y estrategia en una sola respuesta)' : 'separate (una llamada adicional, incluida en el presupuesto)'}.</div>
          </div>}
          {llm.features?.hypothesis_critic_v1 && <label style={S.checkRow}>
            <input type="checkbox" style={S.checkBox} checked={llm.critic_llm === true && supportsLLMCritic(llm.provider)}
              disabled={!supportsLLMCritic(llm.provider)}
              onChange={(e) => setLLMConfig({ critic_llm: e.target.checked })} /> Crítico LLM consultivo (OpenAI o Anthropic directo; una llamada más por iteración, nunca bloquea)
          </label>}
        </div>}
      </fieldset>
      {/* Provider + Model */}
      <div style={S.section}>MODELO LLM</div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>PROVIDER</div>
          <select
            style={S.select}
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
          <div style={S.label}>MODEL</div>
          <select
            style={S.select}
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

      {/* Avanzado: Temperature override (max_tokens es tuning interno, no expuesto) */}
      <div style={S.row}>
        <div style={{ ...S.col, flex: 1 }}>
          <label
            style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer', padding: '6px 0' }}
            title="Por defecto, el sistema ajusta la temperatura del LLM automáticamente según el progreso del run (exploración inicial → refinamiento → re-exploración si se estanca). Solo activá esto si sabés exactamente qué temperatura querés y por qué."
          >
            <input
              type="checkbox"
              checked={!!llm.temperature_override}
              onChange={(e) => setLLMConfig({ temperature_override: e.target.checked })}
              style={{ cursor: 'pointer' }}
            />
            <span style={{ ...S.label, marginBottom: 0 }}>OVERRIDE TEMPERATURA MANUAL</span>
          </label>
          <div style={{ color: '#6b7280', fontSize: 10, marginLeft: 22, marginTop: -2 }}>
            Default: temperatura adaptativa (proporcional al run).
            Exploración inicial 0.7 → refinamiento 0.3 → 0.8 si se estanca → 0.5 después del primer pass.
          </div>
        </div>
        {llm.temperature_override && (
          <div style={{ ...S.col, maxWidth: 130 }}>
            <div style={S.label}>TEMPERATURA</div>
            <input
              type="number" step={0.1} min={0} max={1}
              style={S.input}
              title="Rango seguro [0.0, 1.0] compatible con todos los modelos. 0.0 = determinista; 0.7 = creativo; 1.0 = máxima diversidad."
              value={llm.temperature}
              onChange={(e) => setLLMConfig({ temperature: +e.target.value })}
            />
          </div>
        )}
      </div>

      {/* Dirección + Backtest Mode */}
      <div style={S.section}>ESTRATEGIA</div>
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
        <div style={{ color: '#6b7280', fontSize: 10, marginTop: 2, textAlign: 'right' }}>
          {strategyBrief.length}/{STRATEGY_BRIEF_MAX_LENGTH}
        </div>
      </div>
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
                    : '#6b7280',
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
              style={S.chip(llm.context_timeframes.includes(value), '#a78bfa')}
              onClick={() => handleContextTF(value)}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      {/* Módulos */}
      <div style={{ marginBottom: 8 }}>
        <div style={S.label}>MODULOS DE INDICADORES</div>
        <p>Depth no está disponible para LLM: Cribado no tiene feed depth.</p>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}>
          {LLM_MODULE_OPTIONS.map(({ value, label }) => (
            <label key={value} style={S.checkRow}>
              <input
                type="checkbox"
                style={S.checkBox}
                checked={llm.indicator_filters.modules.includes(value)}
                onChange={() => handleModule(value)}
              />
              <span style={{ color: llm.indicator_filters.modules.includes(value) ? '#e5e7eb' : '#6b7280' }}>
                {label}
              </span>
            </label>
          ))}
        </div>
      </div>

      {/* Iteraciones + Targets */}
      <div style={S.section}>RANGO DE BACKTEST</div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>FECHA DESDE</div>
          <input
            type="date"
            style={S.input}
            value={config.date_from}
            min={dataRange?.min_date || undefined}
            max={dataRange?.max_date || undefined}
            onChange={(e) => setConfig({ date_from: e.target.value })}
          />
        </div>
        <div style={S.col}>
          <div style={S.label}>FECHA HASTA</div>
          <input
            type="date"
            style={S.input}
            value={config.date_to}
            min={dataRange?.min_date || undefined}
            max={dataRange?.max_date || undefined}
            onChange={(e) => setConfig({ date_to: e.target.value })}
          />
        </div>
      </div>
      {dataRange?.min_date && (
        <div style={{ color: '#6b7280', fontSize: 10, marginBottom: 8, marginTop: -4 }}>
          Data disponible: {dataRange.min_date} a {dataRange.max_date} ({dataRange.available_days} días)
        </div>
      )}

      <div style={S.section}>CONTROL DE RUN</div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>MAX ITERACIONES</div>
          <input
            type="number" step={5} min={1}
            style={S.input}
            title="Número máximo de estrategias que el LLM va a generar y backtestar en este run. Más alto = más tiempo y costo. Rango típico: 20–100. El run para antes si se alcanza TARGET PASADAS o se agota el budget."
            value={llm.max_iterations}
            onChange={(e) => setLLMConfig({ max_iterations: +e.target.value })}
          />
        </div>
        <div style={S.col}>
          <div style={S.label}>TARGET PASADAS</div>
          <input
            type="number" step={1} min={1}
            style={S.input}
            title="Cuántas estrategias deben pasar todos los fitness targets para dar el run por exitoso y detenerlo automáticamente. Más bajo = termina antes. Ejemplo: 3 significa &quot;encontrá 3 estrategias buenas y pará&quot;."
            value={llm.target_passed}
            onChange={(e) => setLLMConfig({ target_passed: +e.target.value })}
          />
        </div>
        <div style={S.col}>
          <div style={S.label}>MAX BUDGET USD</div>
          <input
            type="number" step={0.5} min={0.1}
            style={S.input}
            title="Límite de gasto en API del LLM para este run (en USD). El run se detiene si se supera este costo estimado. Más alto = más iteraciones posibles. Ejemplo: 2.0 USD alcanza para ~40–80 iteraciones con Claude Haiku."
            value={llm.max_budget_usd}
            onChange={(e) => setLLMConfig({ max_budget_usd: +e.target.value })}
          />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>MAX FALLOS CONSEC</div>
          <input
            type="number" step={1} min={1}
            style={S.input}
            title="Número máximo de fallos consecutivos (YAML inválido, backtest sin trades, error de parsing) antes de abortar el run. Evita gastar budget si el LLM está generando basura. Recomendado: 3–5."
            value={llm.max_consecutive_failures}
            onChange={(e) => setLLMConfig({ max_consecutive_failures: +e.target.value })}
          />
        </div>
        <div style={S.col}>
          <div style={S.label}>PATIENCE (iter)</div>
          <input
            type="number" step={1} min={1}
            style={S.input}
            title="Iteraciones sin mejora del mejor fitness score antes de abortar el run por estancamiento. Más alto = más tolerante al estancamiento. Recomendado: 10–20. Poner 0 o un número alto para desactivar."
            value={llm.no_improvement_patience}
            onChange={(e) => setLLMConfig({ no_improvement_patience: +e.target.value })}
          />
        </div>
      </div>

      {/* Arquetipos habilitados */}
      <div style={{ marginBottom: 8 }}>
        <div style={S.label}>ARQUETIPOS HABILITADOS</div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}
          title="Restringe el round-robin a un subset de arquetipos. Si seleccionás 1, el loop genera solo ese arquetipo. Si dejás todos activos (default), rota entre los 4. Los arquetipos sin candidatos en el catálogo filtrado se excluyen automáticamente.">
          {ARCHETYPE_OPTIONS.map(({ value, label }) => (
            <button
              key={value}
              type="button"
              style={S.chip(archetypeIsActive(value), '#fb923c')}
              onClick={() => handleArchetype(value)}
            >
              {label}
            </button>
          ))}
        </div>
        <div style={{ color: '#6b7280', fontSize: 10, marginTop: 2 }}>
          {Array.isArray(llm.enabled_archetypes) && llm.enabled_archetypes.length > 0
            ? `Round-robin restringido a ${llm.enabled_archetypes.length} arquetipo(s).`
            : 'Round-robin sobre todos los arquetipos canónicos (default).'}
        </div>
      </div>

      {/* Memoria de runs anteriores */}
      <div style={S.row}>
        <div style={{ ...S.col, flex: 1 }}>
          <div style={S.label}>MODO DE MEMORIA</div>
          <select
            style={S.select}
            value={llm.memory_mode ?? 'off'}
            onChange={(e) => {
              const mode = e.target.value
              // Sincronizar use_memory para compatibilidad backward
              setLLMConfig({ memory_mode: mode, use_memory: mode !== 'off' })
            }}
            title="Controla qué contexto histórico recibe el LLM. 'Sin memoria': no inyecta nada. 'Ganadoras': ejemplos de estrategias que pasaron fitness. 'Aprendizajes': lecciones agregadas (arquetipos, triggers, exits frecuentes). 'Ganadoras + aprendizajes': máximo contexto. El resultado de este run siempre se guarda en memoria si pasa fitness."
          >
            <option value="off">Sin memoria</option>
            <option value="winners">Ganadoras</option>
            <option value="lessons">Aprendizajes</option>
            <option value="both">Ganadoras + aprendizajes</option>
          </select>
          <div style={{ color: '#6b7280', fontSize: 10, marginTop: 3 }}>
            {(llm.memory_mode ?? 'off') === 'off' && 'El LLM no recibe contexto de runs anteriores.'}
            {(llm.memory_mode ?? 'off') === 'winners' && `Inyecta hasta ${llm.memory_top_n ?? 5} ganadoras (mejores por PF) como referencia.`}
            {(llm.memory_mode ?? 'off') === 'lessons' && 'Inyecta aprendizajes agregados: arquetipos, triggers y exits con edge histórico.'}
            {(llm.memory_mode ?? 'off') === 'both' && `Lecciones agregadas + hasta ${llm.memory_top_n ?? 5} ganadoras. Máximo contexto.`}
            {' '}El resultado de este run siempre se guarda en memoria si pasa fitness.
          </div>
        </div>
        {(llm.memory_mode ?? 'off') !== 'off' && (llm.memory_mode ?? 'off') !== 'lessons' && (
          <div style={{ ...S.col, maxWidth: 150 }}>
            <div style={S.label}>REFERENCIAS MÁX</div>
            <input
              type="number" step={1} min={1} max={20}
              style={S.input}
              title="Cap superior de cuántas estrategias ganadoras inyectar al prompt (las mejores por PF). Si la memoria tiene menos entradas, se inyectan todas. Más alto NO mejora resultados — los LLMs ignoran ejemplos después del 5°-7° por 'lost in the middle'. Rango útil: 3–7."
              value={llm.memory_top_n ?? 5}
              onChange={(e) => setLLMConfig({ memory_top_n: +e.target.value })}
            />
          </div>
        )}
      </div>

      <LLMLaunchPreflight />
      <ScreeningGateControls />
      {/* Fitness targets */}
      <div style={S.section}>FITNESS TARGETS</div>
      <div data-testid="fitness-targets-note" style={{ fontSize: 10, color: '#6b7280', lineHeight: 1.45, margin: '2px 0 8px' }}>
        Tus filtros se aplican <b style={{ color: '#9ca3af' }}>dos veces</b>. 1) <b style={{ color: '#fbbf24' }}>Prefiltro en Cribado</b>:
        descartan candidatas sobre métricas aproximadas. 2) <b style={{ color: '#4ade80' }}>Aprobación en Replay completo</b>:
        se vuelven a aplicar sobre fills fieles; solo eso cuenta como aprobada. MIN TRADES en 0 = mínimo automático en el
        Cribado según la ventana (0,15 por día, piso 5). MIN WR y MIN PAYOUT en 0 = sin ese filtro
        (así vienen por defecto). MIN AVG PNL tiene un interruptor y arranca apagado; al activarlo, 0 exige un promedio no perdedor.
        MAX STAG % en 100 = sin ese filtro (por defecto): mide observaciones de equity sin un nuevo máximo,
        incluidos cierres parciales; no mide tiempo transcurrido.
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>MIN PF</div>
          <input type="number" step={0.1} style={S.input}
            title="Profit Factor mínimo aceptable: suma de ganancias / suma de pérdidas. PF &gt; 1 = rentable. PF &gt; 1.5 = bueno. PF &gt; 2 = excelente. Más alto = más estricto. Recomendado para scalping: 1.3–1.6."
            value={llm.fitness_targets.min_pf}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_pf: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MAX DD %</div>
          <input type="number" step={1} style={S.input}
            title="Drawdown máximo permitido como porcentaje del capital. Mide la caída máxima desde un pico. Más bajo = más estricto. Recomendado: 10–20%. Un valor muy bajo puede descartar estrategias buenas por un mal período puntual."
            value={llm.fitness_targets.max_dd}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, max_dd: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MIN TRADES</div>
          <input type="number" step={5} style={S.input}
            title="Número mínimo de operaciones que la estrategia debe ejecutar en el período de backtest. Evita aprobar estrategias con muy pocas muestras (no estadísticamente significativas). Recomendado: 30–100 según el rango de fechas."
            value={llm.fitness_targets.min_trades}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_trades: +e.target.value } })} />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>MIN WR %</div>
          <input type="number" step={1} style={S.input}
            title="Win rate mínimo: porcentaje de trades que cierran en ganancia. Más alto = más estricto. Ojo: un WR alto no implica rentabilidad si el avg loss es mucho mayor que el avg win. Recomendado: 40–55% para scalping con R:R ≥ 1.5."
            value={llm.fitness_targets.min_win_rate}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_win_rate: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MAX CONSEC</div>
          <input type="number" style={S.input}
            title="Máximo de pérdidas consecutivas permitidas. Controla el riesgo psicológico y de drawdown en rachas malas. Más bajo = más estricto. Recomendado: 5–8. Valores muy bajos pueden descartar estrategias rentables por rachas normales."
            value={llm.fitness_targets.max_consec_loss}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, max_consec_loss: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MAX STAG %</div>
          <input type="number" step={5} min={0} max={100} style={S.input}
            title="Porcentaje máximo de observaciones de equity sin nuevos máximos (incluye cierres parciales). No es tiempo transcurrido. 100 desactiva el filtro."
            value={llm.fitness_targets.max_stagnation ?? 100}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, max_stagnation: +e.target.value } })} />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>MIN AVG PNL $</div>
          <label><input type="checkbox" aria-label="Activar filtro de PnL promedio"
            checked={llm.fitness_targets.min_avg_pnl_enabled !== false}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_avg_pnl_enabled: e.target.checked } })} /> Activar</label>
          <input type="number" step={0.1} style={S.input}
            title="PnL promedio mínimo por trade en USD. Usá Activar para habilitar el filtro; 0 exige un promedio no perdedor, no lo desactiva."
            disabled={llm.fitness_targets.min_avg_pnl_enabled === false}
            value={llm.fitness_targets.min_avg_pnl ?? 0}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_avg_pnl: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MIN PAYOUT</div>
          <input type="number" step={0.1} min={0} style={S.input}
            title="Ratio avg_win / avg_loss mínimo. Mide cuánto gana un trade ganador en relación a cuánto pierde un trade perdedor. Payout &gt; 1 = gano más de lo que pierdo en promedio. Poner 0 para desactivar. Recomendado: 1.2–1.8 para scalping."
            value={llm.fitness_targets.min_payout ?? 0}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_payout: +e.target.value } })} />
        </div>
        <div style={S.col} />
      </div>

      {/* Exit constraints avanzados */}
      <div style={S.section}>SALIDAS AVANZADAS — LLM</div>
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, alignItems: 'flex-start', marginBottom: 8 }}>
        <div style={{ color: '#6b7280', fontSize: 11, lineHeight: 1.5 }}>
          Defaults permisivos para exploración: dan espacio al trade sin volver a TP basura ni cierres prematuros.
          <br />
          <span style={{ color: '#9ca3af' }}>max_hold</span> es el tiempo máximo en posición: si no toca SL/TP antes, se cierra por tiempo.
        </div>
        <button
          type="button"
          onClick={applyRecommendedLLMDefaults}
          title="Restaura defaults recomendados para runs LLM: 5 iteraciones, capital 1000, leverage 1, TP1>=2, max_hold 2h-8h."
          style={{
            background: '#0f172a',
            border: '1px solid #3b82f6',
            borderRadius: 4,
            color: '#93c5fd',
            padding: '4px 10px',
            fontFamily: 'monospace',
            fontSize: 11,
            cursor: 'pointer',
            whiteSpace: 'nowrap',
          }}
        >
          APLICAR DEFAULTS
        </button>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>SL MIN %</div>
          <input type="number" step={0.1} min={0.1} style={S.input}
            title="Stop loss mínimo permitido para el LLM. Más bajo = trades más ajustados; demasiado bajo aumenta stop-outs por ruido."
            value={exitRange('sl_range', [0.3, 1.5], 'sl_range_pct')[0]}
            onChange={(e) => setExitRangeValue('sl_range', 0, e.target.value, [0.3, 1.5], 'sl_range_pct')} />
        </div>
        <div style={S.col}>
          <div style={S.label}>SL MAX %</div>
          <input type="number" step={0.1} min={0.1} style={S.input}
            title="Stop loss máximo permitido para el LLM. Default 1.5% para no matar setups por ruido en fast mode."
            value={exitRange('sl_range', [0.3, 1.5], 'sl_range_pct')[1]}
            onChange={(e) => setExitRangeValue('sl_range', 1, e.target.value, [0.3, 1.5], 'sl_range_pct')} />
        </div>
        <div style={S.col}>
          <div style={S.label}>TP1 RR MIN</div>
          <input type="number" step={0.1} min={1} style={S.input}
            title="RR mínimo para TP1. Default 2.0: evita estrategias con edge aparente que no sobreviven fees/slippage."
            value={exitRange('tp1_range', [2.0, 3.5], 'tp_rr_range')[0]}
            onChange={(e) => setExitRangeValue('tp1_range', 0, e.target.value, [2.0, 3.5], 'tp_rr_range')} />
        </div>
        <div style={S.col}>
          <div style={S.label}>TP1 RR MAX</div>
          <input type="number" step={0.1} min={1} style={S.input}
            title="RR máximo para TP1. Default 3.5: permite buscar trades con recorrido sin exigir objetivos imposibles."
            value={exitRange('tp1_range', [2.0, 3.5], 'tp_rr_range')[1]}
            onChange={(e) => setExitRangeValue('tp1_range', 1, e.target.value, [2.0, 3.5], 'tp_rr_range')} />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>TP2 RR MIN</div>
          <input type="number" step={0.1} min={1} style={S.input}
            title="RR mínimo para TP2 si el LLM propone segundo objetivo."
            value={exitRange('tp2_range', [3.0, 5.0])[0]}
            onChange={(e) => setExitRangeValue('tp2_range', 0, e.target.value, [3.0, 5.0])} />
        </div>
        <div style={S.col}>
          <div style={S.label}>TP2 RR MAX</div>
          <input type="number" step={0.1} min={1} style={S.input}
            title="RR máximo para TP2."
            value={exitRange('tp2_range', [3.0, 5.0])[1]}
            onChange={(e) => setExitRangeValue('tp2_range', 1, e.target.value, [3.0, 5.0])} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MAX HOLD MIN S</div>
          <input type="number" step={300} min={300} style={S.input}
            title="Tiempo mínimo permitido para max_hold_seconds. 7200s = 2h."
            value={exitRange('max_hold_range', [7200, 28800], 'max_hold_seconds')[0]}
            onChange={(e) => setExitRangeValue('max_hold_range', 0, e.target.value, [7200, 28800], 'max_hold_seconds')} />
        </div>
        <div style={S.col}>
          <div style={S.label}>MAX HOLD MAX S</div>
          <input type="number" step={300} min={300} style={S.input}
            title="Tiempo máximo permitido para max_hold_seconds. 28800s = 8h. Default midpoint ≈ 14400s (4h)."
            value={exitRange('max_hold_range', [7200, 28800], 'max_hold_seconds')[1]}
            onChange={(e) => setExitRangeValue('max_hold_range', 1, e.target.value, [7200, 28800], 'max_hold_seconds')} />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>TP1 CLOSE %</div>
          <input type="number" step={5} min={1} max={100} style={S.input}
            title="Porcentaje cerrado en TP1. Default 100% para evitar trailing/fees extra durante exploración."
            value={exitRange('tp1_close_range', [100, 100])[0]}
            onChange={(e) => setExitConstraints({ tp1_close_range: [Number(e.target.value), Number(e.target.value)] })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>TRAILING</div>
          <select style={S.select}
            title="Tipos de trailing permitidos. Breakeven es el default más conservador; none desactiva trailing."
            value={(exitConstraints.trailing_types || ['breakeven'])[0] || 'none'}
            onChange={(e) => setExitConstraints({ trailing_types: e.target.value === 'none' ? [] : [e.target.value] })}>
            <option value="none">none</option>
            <option value="breakeven">breakeven</option>
          </select>
        </div>
        <div style={S.col}>
          <div style={S.label}>CTX INVALIDATION</div>
          <select style={S.select}
            title="Para scalping/intraday default deny: el contexto no debe cerrar prematuramente trades del trigger."
            value={exitConstraints.context_invalidation || 'deny'}
            onChange={(e) => setExitConstraints({ context_invalidation: e.target.value })}>
            <option value="deny">deny</option>
            <option value="optional">optional</option>
            <option value="allow">allow</option>
          </select>
        </div>
        <div style={S.col}>
          <div style={S.label}>EXHAUSTION EXIT</div>
          <select style={S.select}
            title="Default deny durante exploración: evita que salidas por agotamiento cierren setups antes de medir edge base."
            value={exitConstraints.exit_on_exhaustion || 'deny'}
            onChange={(e) => setExitConstraints({ exit_on_exhaustion: e.target.value })}>
            <option value="deny">deny</option>
            <option value="optional">optional</option>
            <option value="allow">allow</option>
          </select>
        </div>
      </div>

      {/* Capital + Leverage */}
      <div style={S.section}>BACKTEST CAPITAL</div>
      <SoundNotificationControl
        enabled={!!config.notification_sound_enabled}
        onChange={(v) => setConfig({ notification_sound_enabled: v })}
      />
      <div style={S.row}>
        <div style={{ ...S.col, maxWidth: 120 }}>
          <div style={S.label}>CAPITAL USDT</div>
          <input type="number" step={100} style={S.input}
            value={llm.initial_capital}
            onChange={(e) => setLLMConfig({ initial_capital: +e.target.value })} />
        </div>
        <div style={{ ...S.col, maxWidth: 80 }}>
          <div style={S.label}>LEVERAGE</div>
          <input type="number" min={1} max={50} style={S.input}
            value={llm.leverage}
            onChange={(e) => setLLMConfig({ leverage: +e.target.value })} />
        </div>
      </div>

      {/* Dry Run control removed (2026-11-12): it was permanently disabled and the
          web flow (milestone) needs screened candidates, so a no-backtest run can
          never produce one. The backend/CLI `dry_run` option is unchanged. */}
    </div>
  )
}

// ── Componente principal ──────────────────────────────────────────────────────

export default function ConfigPanel() {
  const { config, status, loading, setConfig, setCombinator, startRun, stopRun, pauseRun, resumeRun } =
    useGeneratorStore()
  const startLLMRun = useGeneratorStore((s) => s.startLLMRun)
  const runType = useGeneratorStore((s) => s.runType)

  const [activeTab, setActiveTab] = useState('auto')
  const [showAdvanced, setShowAdvanced] = useState(false)

  const c = config.combinator
  const isRunning = status === 'started' || status === 'generating' || status === 'backtesting' || status === 'paused'
  const hasRequiredModules = c.modules.includes('orderflow') || c.modules.includes('general')
  const strategyBrief = typeof config.llm.strategy_brief === 'string' ? config.llm.strategy_brief : ''
  const llmBriefMissing = !strategyBrief.trim()

  // ── Handlers ────────────────────────────────────────────────────────────

  const handleModuleToggle = (mod) => {
    const mods = c.modules.includes(mod)
      ? c.modules.filter((m) => m !== mod)
      : [...c.modules, mod]
    if (mods.length === 0) return
    setCombinator({ modules: mods })
  }

  const handleRun = async () => {
    if (config.notification_sound_enabled) primeGeneratorDoneSound()

    if (activeTab === 'llm') {
      await startLLMRun()
    } else {
      // Config auto: manda todo (combinator ya incluye sizing_mode y campos de sizing)
      const autoConfig = {
        mode: 'auto',
        combinator: { ...c, backtest_mode: 'precise' },
        date_from: config.date_from,
        date_to: config.date_to,
        initial_capital: config.initial_capital,
        leverage: config.leverage,
        slippage_pct: config.slippage_pct,
        taker_fee: config.taker_fee,
        maker_fee: config.maker_fee,
        min_profit_factor: config.min_profit_factor,
        max_drawdown_pct: config.max_drawdown_pct,
        min_trades: config.min_trades,
        min_win_rate: config.min_win_rate,
        max_consecutive_losses: config.max_consecutive_losses,
        min_avg_trade_pnl: config.min_avg_trade_pnl,
        min_avg_trade_pnl_enabled: config.min_avg_trade_pnl_enabled,
        screening_gates: config.screening_gates,
        max_stagnation_pct: config.max_stagnation_pct,
        shuffle: config.shuffle,
        seed: config.seed || null,
      }
      await startRun(autoConfig)

    }
  }

  // ── Render ───────────────────────────────────────────────────────────────

  return (
    <div className="bg-panel" style={S.wrap}>
      <div style={S.title}>Generador de Estrategias</div>

      {/* Tabs */}
      <div style={{ display: 'flex', borderBottom: '1px solid #1f2937', marginBottom: 10, gap: 2 }}>
        {['auto', 'llm'].map((t) => (
          <button key={t} style={S.tab(activeTab === t)} onClick={() => setActiveTab(t)}>
            {t === 'auto' ? 'AUTO' : 'LLM'}
          </button>
        ))}
      </div>

      {/* ── Tab: AUTO ─────────────────────────────────────────────────── */}
      {activeTab === 'auto' && (
        <div>
          {/* Módulos */}
          <div style={S.section}>MODULOS</div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, marginBottom: 8 }}>
            {[
              { id: 'orderflow', label: 'Order Flow' },
              { id: 'depth', label: 'Depth' },
              { id: 'general', label: 'General' },
            ].map(({ id, label }) => (
              <label key={id} style={S.checkRow}>
                <input
                  type="checkbox"
                  style={S.checkBox}
                  checked={c.modules.includes(id)}
                  onChange={() => handleModuleToggle(id)}
                />
                <span style={{ color: c.modules.includes(id) ? '#e5e7eb' : '#6b7280' }}>{label}</span>
              </label>
            ))}
          </div>
          {/* Warning si no hay módulos con indicadores required */}
          {!hasRequiredModules && (
            <div style={{
              background: '#451a03',
              border: '1px solid #f59e0b',
              borderRadius: 4,
              padding: '5px 8px',
              fontSize: 10,
              color: '#fbbf24',
              marginBottom: 8,
            }}>
              ⚠ Selecciona al menos General o Order Flow — sin módulos con indicadores required no se pueden generar estrategias.
            </div>
          )}
          {/* Info: General solo — menos señales pero funciona */}
          {c.modules.includes('general') && !c.modules.includes('orderflow') && (
            <div style={{
              background: '#0f172a',
              border: '1px solid #1e3a5f',
              borderRadius: 4,
              padding: '5px 8px',
              fontSize: 10,
              color: '#60a5fa',
              marginBottom: 8,
            }}>
              ℹ Solo General activo — triggers disponibles: VWAP tap, Volume Profile, breakouts de niveles, OI flush, volumen inusual. Las señales son menos frecuentes que con Order Flow. Aumenta el rango de fechas si obtenés pocos trades.
            </div>
          )}

          {/* Num indicadores + Dirección */}
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>INDICADORES (min / max)</div>
              <div style={{ display: 'flex', gap: 4 }}>
                <input
                  type="number"
                  min={1} max={5}
                  style={{ ...S.input, width: 54 }}
                  value={c.num_indicators[0]}
                  onChange={(e) => {
                    const v = +e.target.value
                    setCombinator({ num_indicators: [v, Math.max(v, c.num_indicators[1])] })
                  }}
                />
                <input
                  type="number"
                  min={1} max={6}
                  style={{ ...S.input, width: 54 }}
                  value={c.num_indicators[1]}
                  onChange={(e) => {
                    const v = +e.target.value
                    setCombinator({ num_indicators: [Math.min(c.num_indicators[0], v), v] })
                  }}
                />
              </div>
            </div>
            <div style={S.col}>
              <div style={S.label}>DIRECCION</div>
              <div style={{ display: 'flex', gap: 6 }}>
                {['LONG', 'SHORT', 'BOTH'].map((d) => (
                  <label key={d} style={{ display: 'flex', alignItems: 'center', gap: 3, cursor: 'pointer' }}>
                    <input
                      type="radio"
                      name="direction"
                      style={{ accentColor: d === 'LONG' ? '#22c55e' : d === 'SHORT' ? '#ef4444' : '#3b82f6', cursor: 'pointer' }}
                      checked={c.direction === d}
                      onChange={() => setCombinator({ direction: d })}
                    />
                    <span style={{
                      color: c.direction === d
                        ? (d === 'LONG' ? '#4ade80' : d === 'SHORT' ? '#f87171' : '#93c5fd')
                        : '#6b7280',
                      fontSize: 11,
                    }}>
                      {d}
                    </span>
                  </label>
                ))}
              </div>
            </div>
          </div>

          {/* Timeframes */}
          <div style={{ marginBottom: 8 }}>
            <div style={S.label}>TIMEFRAMES</div>
            <ChipSelect
              options={TF_OPTIONS}
              value={c.timeframes}
              onChange={(v) => setCombinator({ timeframes: v })}
              color="#3b82f6"
            />
          </div>

          {/* Market Modes */}
          <div style={{ marginBottom: 8 }}>
            <div style={S.label}>MODOS DE MERCADO</div>
            <ChipSelect
              options={MM_OPTIONS}
              value={c.allowed_market_modes}
              onChange={(v) => setCombinator({ allowed_market_modes: v })}
              color="#a78bfa"
            />
          </div>

          {/* SL Range */}
          <div style={S.section}>STOP LOSS</div>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>SL MIN %</div>
              <input
                type="number"
                step={0.1}
                style={S.input}
                value={c.sl_range[0]}
                onChange={(e) => setCombinator({ sl_range: clampRangePair(c.sl_range, 0, +e.target.value) })}
              />
            </div>
            <div style={S.col}>
              <div style={S.label}>SL MAX %</div>
              <input
                type="number"
                step={0.1}
                style={S.input}
                value={c.sl_range[1]}
                onChange={(e) => setCombinator({ sl_range: clampRangePair(c.sl_range, 1, +e.target.value) })}
              />
            </div>
            <div style={{ ...S.col, maxWidth: 70 }}>
              <div style={S.label}>PASO</div>
              <input
                type="number"
                step={0.05}
                style={S.input}
                value={c.sl_step}
                onChange={(e) => setCombinator({ sl_step: +e.target.value })}
              />
            </div>
          </div>

          {/* TP */}
          <div style={S.section}>TAKE PROFIT</div>
          <div style={{ marginBottom: 8 }}>
            <div style={S.label}>TIPO</div>
            <select
              style={{ ...S.select, width: 'auto' }}
              value={c.tp_type}
              onChange={(e) => setCombinator({ tp_type: e.target.value })}
            >
              <option value="rr_ratio">R:R Ratio (recomendado)</option>
              <option value="fixed_pct">Fixed %</option>
            </select>
          </div>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>TP1 MIN / MAX</div>
              <div style={{ display: 'flex', gap: 4 }}>
                <input type="number" step={0.1} style={{ ...S.input, width: 60 }}
                  value={c.tp1_range[0]}
                  onChange={(e) => setCombinator({ tp1_range: clampRangePair(c.tp1_range, 0, +e.target.value) })} />
                <input type="number" step={0.1} style={{ ...S.input, width: 60 }}
                  value={c.tp1_range[1]}
                  onChange={(e) => setCombinator({ tp1_range: clampRangePair(c.tp1_range, 1, +e.target.value) })} />
              </div>
            </div>
            <div style={S.col}>
              <div style={S.label}>TP2 MIN / MAX</div>
              <div style={{ display: 'flex', gap: 4 }}>
                <input type="number" step={0.1} style={{ ...S.input, width: 60 }}
                  value={c.tp2_range[0]}
                  onChange={(e) => setCombinator({ tp2_range: clampRangePair(c.tp2_range, 0, +e.target.value) })} />
                <input type="number" step={0.1} style={{ ...S.input, width: 60 }}
                  value={c.tp2_range[1]}
                  onChange={(e) => setCombinator({ tp2_range: clampRangePair(c.tp2_range, 1, +e.target.value) })} />
              </div>
            </div>
          </div>

          {/* Max hold + Trailing */}
          <div style={S.section}>GESTION DE POSICION</div>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>MAX HOLD (seg min / max)</div>
              <div style={{ display: 'flex', gap: 4 }}>
                <input type="number" step={60} style={{ ...S.input, width: 70 }}
                  value={c.max_hold_range[0]}
                  onChange={(e) => setCombinator({ max_hold_range: clampRangePair(c.max_hold_range, 0, +e.target.value) })} />
                <input type="number" step={60} style={{ ...S.input, width: 70 }}
                  value={c.max_hold_range[1]}
                  onChange={(e) => setCombinator({ max_hold_range: clampRangePair(c.max_hold_range, 1, +e.target.value) })} />
              </div>
            </div>
          </div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginBottom: 8 }}>
            <Toggle value={c.trailing_enabled} onChange={(v) => setCombinator({ trailing_enabled: v })} />
            <span style={{ color: c.trailing_enabled ? '#e5e7eb' : '#6b7280', fontSize: 11 }}>
              Trailing Stop
            </span>
            {c.trailing_enabled && (
              <select style={{ ...S.select, width: 'auto', marginLeft: 4 }}
                value={c.trailing_type}
                onChange={(e) => setCombinator({ trailing_type: e.target.value })}>
                <option value="structure">Structure (VPOC/swing)</option>
                <option value="percentage">Percentage</option>
                <option value="breakeven">Breakeven</option>
              </select>
            )}
          </div>

          {/* Position Sizing */}
          <div style={S.section}>POSITION SIZING</div>
          <div style={{ marginBottom: 8 }}>
            <div style={S.label}>MODO</div>
            <div style={{ display: 'flex', gap: 6 }}>
              {[
                { value: 'convergence', label: 'Convergencia (% capital)' },
                { value: 'fixed_usd', label: 'Monto fijo (USD)' },
              ].map((opt) => (
                <label key={opt.value} style={{ display: 'flex', alignItems: 'center', gap: 4, cursor: 'pointer' }}>
                  <input
                    type="radio"
                    name="sizing_mode_auto"
                    style={{ accentColor: '#3b82f6', cursor: 'pointer' }}
                    checked={c.sizing_mode === opt.value}
                    onChange={() => setCombinator({ sizing_mode: opt.value })}
                  />
                  <span style={{ color: c.sizing_mode === opt.value ? '#93c5fd' : '#6b7280', fontSize: 11 }}>
                    {opt.label}
                  </span>
                </label>
              ))}
            </div>
          </div>

          {c.sizing_mode === 'convergence' && (
            <div style={S.row}>
              <div style={S.col}>
                <div style={S.label}>BASE %</div>
                <input type="number" step={0.1} min={0.1} style={S.input}
                  value={c.base_pct}
                  onChange={(e) => setCombinator({ base_pct: +e.target.value })} />
              </div>
              <div style={S.col}>
                <div style={S.label}>+% EXTRA OPC</div>
                <input type="number" step={0.05} min={0} style={S.input}
                  value={c.per_extra_optional}
                  onChange={(e) => setCombinator({ per_extra_optional: +e.target.value })} />
              </div>
              <div style={S.col}>
                <div style={S.label}>MAX %</div>
                <input type="number" step={0.5} min={0.1} style={S.input}
                  value={c.max_pct}
                  onChange={(e) => setCombinator({ max_pct: +e.target.value })} />
              </div>
            </div>
          )}

          {c.sizing_mode === 'fixed_usd' && (
            <div style={S.row}>
              <div style={{ ...S.col, maxWidth: 140 }}>
                <div style={S.label}>MONTO FIJO (USDT)</div>
                <input type="number" step={10} min={1} style={S.input}
                  value={c.fixed_usd_amount}
                  onChange={(e) => setCombinator({ fixed_usd_amount: +e.target.value })} />
              </div>
              <div style={{ ...S.col, display: 'flex', alignItems: 'flex-end', paddingBottom: 2 }}>
                <span style={{ color: '#6b7280', fontSize: 10 }}>
                  Monto fijo por operación independiente del capital total
                </span>
              </div>
            </div>
          )}

          {/* Max estrategias + Modo */}
          <div style={S.section}>GENERACION</div>
          <div style={S.row}>
            <div style={{ ...S.col, maxWidth: 120 }}>
              <div style={S.label}>MAX ESTRATEGIAS</div>
              <input type="number" step={10} style={S.input}
                value={c.max_strategies}
                onChange={(e) => setCombinator({ max_strategies: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MODO</div>
              <div>Cribado Nautilus (precise)</div>
            </div>
          </div>
        </div>
      )}

      {/* ── Tab: LLM ──────────────────────────────────────────────── */}
      {activeTab === 'llm' && <LLMConfigSection />}

      {/* ── Sección común: Backtest Config (solo auto/manual) ────────── */}
      {activeTab !== 'llm' && (<div>
      <div style={S.section}>BACKTEST</div>
      <SoundNotificationControl
        enabled={!!config.notification_sound_enabled}
        onChange={(v) => setConfig({ notification_sound_enabled: v })}
      />

      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>FECHA DESDE</div>
          <input type="date" style={S.input}
            value={config.date_from}
            onChange={(e) => setConfig({ date_from: e.target.value })} />
        </div>
        <div style={S.col}>
          <div style={S.label}>FECHA HASTA</div>
          <input type="date" style={S.input}
            value={config.date_to}
            onChange={(e) => setConfig({ date_to: e.target.value })} />
        </div>
      </div>
      <div style={S.row}>
        <div style={{ ...S.col, maxWidth: 100 }}>
          <div style={S.label}>CAPITAL USDT</div>
          <input type="number" style={S.input}
            value={config.initial_capital}
            onChange={(e) => setConfig({ initial_capital: +e.target.value })} />
        </div>
        <div style={{ ...S.col, maxWidth: 80 }}>
          <div style={S.label}>LEVERAGE</div>
          <input type="number" min={1} max={50} style={S.input}
            value={config.leverage}
            onChange={(e) => setConfig({ leverage: +e.target.value })} />
        </div>
        <div style={{ ...S.col, maxWidth: 80 }}>
          <div style={S.label}>SLIPPAGE %</div>
          <input type="number" step={0.001} style={S.input}
            value={config.slippage_pct}
            onChange={(e) => setConfig({ slippage_pct: +e.target.value })} />
        </div>
      </div>

      {/* Advanced filters accordion */}
      <button
        style={{
          background: 'transparent',
          border: 'none',
          color: '#6b7280',
          fontFamily: 'monospace',
          fontSize: 11,
          cursor: 'pointer',
          padding: '4px 0',
          display: 'flex',
          alignItems: 'center',
          gap: 4,
          width: '100%',
          textAlign: 'left',
          marginTop: 4,
        }}
        onClick={() => setShowAdvanced((v) => !v)}
      >
        <span>{showAdvanced ? '▾' : '▸'}</span>
        <span>FILTROS DE FITNESS {showAdvanced ? '' : '(expandir)'}</span>
      </button>

      {showAdvanced && (
        <div style={{ marginTop: 4 }}>
          <ScreeningGateControls />
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>MIN PF</div>
              <input type="number" step={0.1} style={S.input}
                value={config.min_profit_factor}
                onChange={(e) => setConfig({ min_profit_factor: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MAX DD %</div>
              <input type="number" step={1} style={S.input}
                value={config.max_drawdown_pct}
                onChange={(e) => setConfig({ max_drawdown_pct: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MIN TRADES</div>
              <input type="number" step={5} style={S.input}
                value={config.min_trades}
                onChange={(e) => setConfig({ min_trades: +e.target.value })} />
            </div>
          </div>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>MIN WR %</div>
              <input type="number" step={1} style={S.input}
                value={config.min_win_rate}
                onChange={(e) => setConfig({ min_win_rate: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MAX CONSEC</div>
              <input type="number" style={S.input}
                value={config.max_consecutive_losses}
                onChange={(e) => setConfig({ max_consecutive_losses: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MAX STAG %</div>
              <input type="number" step={5} style={S.input}
                value={config.max_stagnation_pct}
                onChange={(e) => setConfig({ max_stagnation_pct: +e.target.value })} />
            </div>
          </div>
          <div style={S.row}>
            <div style={S.col}>
              <label><input type="checkbox" aria-label="Activar filtro de PnL promedio AUTO"
                checked={config.min_avg_trade_pnl_enabled !== false}
                onChange={(e) => setConfig({ min_avg_trade_pnl_enabled: e.target.checked })} /> MIN AVG PNL $</label>
              <input type="number" step={0.1} style={S.input}
                aria-label="PnL promedio mínimo AUTO"
                disabled={config.min_avg_trade_pnl_enabled === false}
                value={config.min_avg_trade_pnl}
                onChange={(e) => setConfig({ min_avg_trade_pnl: +e.target.value })} />
            </div>
          </div>
          <div style={S.row}>
            <div style={{ ...S.col, maxWidth: 120 }}>
              <div style={S.label}>TAKER FEE (dec)</div>
              <input type="number" step={0.00001} style={S.input}
                value={config.taker_fee}
                onChange={(e) => setConfig({ taker_fee: +e.target.value })} />
            </div>
            <div style={{ ...S.col, maxWidth: 120 }}>
              <div style={S.label}>MAKER FEE (dec)</div>
              <input type="number" step={0.00001} style={S.input}
                value={config.maker_fee}
                onChange={(e) => setConfig({ maker_fee: +e.target.value })} />
            </div>
          </div>
        </div>
      )}

      </div>)}

      {!isRunning && loading && <p role="status" style={{ color: '#fbbf24', fontSize: 10 }}>Esperá a que termine la operación en curso.</p>}
      {!isRunning && activeTab === 'llm' && llmBriefMissing && <p style={{ color: '#fbbf24', fontSize: 10 }}>Completá el brief de estrategia para iniciar.</p>}
      {/* Botones Run / Pause / Stop */}
      {isRunning || status === 'paused' ? (
        <div style={{ display: 'flex', gap: 6, marginTop: 6 }}>
          {/* AUTO and MANUAL both run as a detached Nautilus subprocess with
              no pause/resume mechanism (backend rejects both with HTTP 501
              — see generator_routes.py _is_subprocess_run). Only STOP is
              offered for runType 'auto'/'manual'; only 'llm' gets pause. */}
          {runType === 'llm' && (
            status === 'paused' ? (
              <button
                style={{
                  ...S.btnRun(false),
                  flex: 1,
                  marginTop: 0,
                  background: '#22c55e',
                }}
                onClick={resumeRun}
                title="Reanudar el run LLM — el worker retomará en la próxima iteración (~5s)"
              >
                ▶ REANUDAR
              </button>
            ) : (
              <button
                style={{
                  ...S.btnRun(false),
                  flex: 1,
                  marginTop: 0,
                  background: '#f59e0b',
                  color: '#000',
                }}
                onClick={pauseRun}
                title="Pausar el run LLM entre iteraciones — la iteración actual termina antes de pausar (~5s)"
              >
                ⏸ PAUSAR
              </button>
            )
          )}
          <button
            style={{ ...S.btnStop, flex: 1, marginTop: 0 }}
            onClick={stopRun}
          >
            ■ DETENER
          </button>
        </div>
      ) : (
        <button
          style={S.btnRun(loading || (activeTab === 'auto' && !hasRequiredModules) || (activeTab === 'llm' && llmBriefMissing))}
          onClick={handleRun}
          disabled={loading || (activeTab === 'auto' && !hasRequiredModules) || (activeTab === 'llm' && llmBriefMissing)}
        >
          {loading
            ? '...'
            : activeTab === 'llm'
            ? '▶ INICIAR LLM'
            : '▶ GENERATE & BACKTEST'}
        </button>
      )}
    </div>
  )
}
