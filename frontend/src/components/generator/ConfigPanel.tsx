import { Fragment, useState, useEffect } from 'react'
import { DEFAULT_CONFIG, runExecutionRequest, useGeneratorStore, validRunExecution } from '../../hooks/useGenerator'
import ExecutionSection from './launch/ExecutionSection'
import { playGeneratorDoneSound, primeGeneratorDoneSound } from '../../utils/generatorSound'
import { clampRangePair } from '../../utils/rangeHelpers'
import { formatNumber } from '../../utils/format'
import { ScreeningGateControls, LLMLaunchPreflight } from './LaunchReadiness'
import HelpPopover from './HelpPopover'
import HypothesisSection from './launch/HypothesisSection'
import ScopeSection from './launch/ScopeSection'
import CompositionSection from './launch/CompositionSection'
import WindowSection from './launch/WindowSection'
import ModelBudgetSection from './launch/ModelBudgetSection'
import AdvancedOptions from './launch/AdvancedOptions'
import { autoChangesFromDefault, autoGroupChangeCount, changesFromDefault, formatChangeValue, groupChangeCount, changeCountLabel } from './launch/changeCounters'
import UniverseSection from './launch/auto/UniverseSection'
import MarketSection from './launch/auto/MarketSection'
import ExitsSection from './launch/auto/ExitsSection'
import SizingSection from './launch/auto/SizingSection'
import MinNotionalWarning from './launch/auto/MinNotionalWarning'
import GenerationSection from './launch/auto/GenerationSection'
import BacktestSection from './launch/auto/BacktestSection'
import FitnessSection from './launch/auto/FitnessSection'
import NotificationSection from './launch/auto/NotificationSection'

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
  label: { color: 'var(--secondary)', marginBottom: 3, fontSize: 11 },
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
    color: active ? '#f9fafb' : 'var(--secondary)',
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
    color: active ? (color || '#93c5fd') : 'var(--secondary)',
    fontFamily: 'monospace',
    fontSize: 11,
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
            className="gen-choice-chip"
            aria-pressed={isActive}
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
          <div style={{ color: 'var(--secondary)', fontSize: 11, marginTop: 2 }}>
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
              fontSize: 11,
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

const LLM_MODULE_OPTIONS = [
  { value: 'orderflow', label: 'Order Flow' },
  { value: 'general', label: 'General' },
  { value: 'technical', label: 'Técnicos (RSI, MACD, ATR…)' },
]

function LLMConfigSection() {
  const llm = useGeneratorStore((s) => s.config.llm)
  const strategyBrief = typeof llm.strategy_brief === 'string' ? llm.strategy_brief : ''
  const setLLMConfig = useGeneratorStore((s) => s.setLLMConfig)
  const llmPreflight = useGeneratorStore((s) => s.llmPreflight)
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

  const advanced = (group: string) => <AdvancedOptions count={changeCountLabel(groupChangeCount(config, group))} group={group} llm={llm} setLLMConfig={setLLMConfig} config={config} setConfig={setConfig} S={S} handleModule={handleModule} ARCHETYPE_OPTIONS={ARCHETYPE_OPTIONS} archetypeIsActive={archetypeIsActive} handleArchetype={handleArchetype} exitRange={exitRange} exitConstraints={exitConstraints} setExitConstraints={setExitConstraints} setExitRangeValue={setExitRangeValue} applyRecommendedLLMDefaults={applyRecommendedLLMDefaults} SoundNotificationControl={SoundNotificationControl} LLM_MODULE_OPTIONS={LLM_MODULE_OPTIONS} />
  return <>
    <section className="gen-board-left" aria-label="Nueva búsqueda">
      <h2>Nueva búsqueda</h2>
      <HypothesisSection strategyBrief={strategyBrief} setLLMConfig={setLLMConfig} S={S} />
      <ScopeSection llm={llm} setLLMConfig={setLLMConfig} S={S} handleTriggerTF={handleTriggerTF} handleContextTF={handleContextTF} />
      <WindowSection config={config} setConfig={setConfig} dataRange={dataRange} report={llmPreflight} S={S} />
    </section>
    <section className="gen-board-inspector" aria-label="Inspector de configuración">
      <h2>Inspector de configuración</h2>
      <div className="gen-board-columns">
        <div><ModelBudgetSection llm={llm} setLLMConfig={setLLMConfig} llmLoadingProviders={llmLoadingProviders} llmLoadingModels={llmLoadingModels} llmProviders={llmProviders} modelsForProvider={modelsForProvider} S={S} count={changeCountLabel(groupChangeCount(config, 'model'))} />{advanced('memory')}{advanced('modules')}{advanced('activity')}</div>
        <div>{advanced('fitness')}{advanced('exits')}{advanced('capital')}</div>
        <div>{advanced('loop')}<div><span className="gen-group-count">{changeCountLabel(groupChangeCount(config, 'composition'))}</span><CompositionSection llm={llm} setLLMConfig={setLLMConfig} /></div>{advanced('experimental')}</div>
      </div>
    </section>
  </>
}

// ── Componente principal ──────────────────────────────────────────────────────

export default function ConfigPanel({ mode, onModeChange }: { mode?: 'auto' | 'llm'; onModeChange?: (mode: 'auto' | 'llm') => void } = {}) {
  const { config, status, loading, setConfig, setCombinator, startRun, stopRun, pauseRun, resumeRun } =
    useGeneratorStore()
  const startLLMRun = useGeneratorStore((s) => s.startLLMRun)
  const llmPreflight = useGeneratorStore((s) => s.llmPreflight)
  const runType = useGeneratorStore((s) => s.runType)

  const [localTab, setLocalTab] = useState<'auto' | 'llm'>('auto')
  const activeTab = mode ?? localTab
  const setActiveTab = (next: 'auto' | 'llm') => { setLocalTab(next); onModeChange?.(next) }
  const [showAdvanced, setShowAdvanced] = useState(true)
  const [autoReviewed, setAutoReviewed] = useState(false)
  const [fidelityStatus, setFidelityStatus] = useState('')

  const c = config.combinator
  const isRunning = status === 'started' || status === 'generating' || status === 'backtesting' || status === 'paused'
  const hasRequiredModules = c.modules.includes('orderflow') || c.modules.includes('general')
  const strategyBrief = typeof config.llm.strategy_brief === 'string' ? config.llm.strategy_brief : ''
  const llmBriefMissing = !strategyBrief.trim()
  const invalidExecution = !validRunExecution(config.execution)

  // ── Handlers ────────────────────────────────────────────────────────────

  const handleModuleToggle = (mod) => {
    const mods = c.modules.includes(mod)
      ? c.modules.filter((m) => m !== mod)
      : [...c.modules, mod]
    if (mods.length === 0) return
    setCombinator({ modules: mods })
  }

  const handleRun = async () => {
    if (invalidExecution) return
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
        ...runExecutionRequest(config.execution),
        max_stagnation_pct: config.max_stagnation_pct,
        shuffle: config.shuffle,
        seed: config.seed || null,
      }
      await startRun(autoConfig)

    }
  }

  const autoCount = (group: string) => changeCountLabel(autoGroupChangeCount(config, group))
  const formatAutoValue = (value: any): string => typeof value === 'number' ? formatNumber(value, 8).replace(/,?0+$/, '') : Array.isArray(value) ? value.map(formatAutoValue).join(', ') : formatChangeValue(value)
  const resetAuto = () => {
    const defaults = structuredClone(DEFAULT_CONFIG)
    const { llm, mode, manual_yaml, ...autoDefaults } = defaults
    setConfig({ ...autoDefaults, execution: undefined })
    setAutoReviewed(false)
  }

  // ── Render ───────────────────────────────────────────────────────────────

  return (
    <div className="gen-board-root">

      {/* Tabs */}
      {mode === undefined && <div style={{ display: 'flex', borderBottom: '1px solid #1f2937', marginBottom: 10, gap: 2 }}>
        {(['auto', 'llm'] as const).map((t) => (
          <button key={t} style={S.tab(activeTab === t)} onClick={() => setActiveTab(t)}>
            {t === 'auto' ? 'AUTO' : 'LLM'}
          </button>
        ))}
      </div>}

      <div className={activeTab === 'llm' ? 'gen-launch-layout gen-board' : 'gen-launch-layout gen-board gen-auto-board'}><div className="gen-board-content">
      {activeTab === 'auto' && <div className="gen-auto-columns">
        <div className="gen-auto-column">
          <UniverseSection count={autoCount('universe')} c={c} setCombinator={setCombinator} handleModuleToggle={handleModuleToggle} hasRequiredModules={hasRequiredModules} S={S} />
          <MarketSection count={autoCount('market')} c={c} setCombinator={setCombinator} S={S} ChipSelect={ChipSelect} TF_OPTIONS={TF_OPTIONS} MM_OPTIONS={MM_OPTIONS} />
          <section className="gen-form-section" aria-label="Resumen de la búsqueda"><h2>Resumen de la búsqueda</h2><p>Universo: {c.modules.join(' · ')} · {formatAutoValue(c.num_indicators)} indicadores</p><p>Dirección: {c.direction} · Timeframes: {c.timeframes.map((tf, index) => <Fragment key={tf}>{index > 0 && ' · '}<span style={{ color: `var(--tf-${tf === '1m' || tf === '3m' ? '5m' : tf.toLowerCase()})` }}>{tf}</span></Fragment>)}</p><p>Mercado: {c.allowed_market_modes.join(' · ')}</p><p>Salidas: SL {formatAutoValue(c.sl_range)} % · {c.tp_type} · TP1 {formatAutoValue(c.tp1_range)} · TP2 {formatAutoValue(c.tp2_range)} · hold {formatAutoValue(c.max_hold_range)} s · trailing {c.trailing_enabled ? c.trailing_type : 'OFF'}</p><p>Tamaño: {c.sizing_mode === 'fixed_usd' ? `${formatAutoValue(c.fixed_usd_amount)} USDT` : `Base ${formatAutoValue(c.base_pct)} % · extra ${formatAutoValue(c.per_extra_optional)} % · máx. ${formatAutoValue(c.max_pct)} %`}</p><p>Ventana: {config.date_from} → {config.date_to}</p><p>Filtros: PF ≥ {formatAutoValue(config.min_profit_factor)} · DD ≤ {formatAutoValue(config.max_drawdown_pct)} % · trades ≥ {formatAutoValue(config.min_trades)} · WR ≥ {formatAutoValue(config.min_win_rate)} %</p></section>
        </div><div className="gen-auto-column">
          <NotificationSection count={autoCount('notification')} config={config} setConfig={setConfig} SoundNotificationControl={SoundNotificationControl} />
          <ExitsSection count={autoCount('exits')} c={c} setCombinator={setCombinator} S={S} Toggle={Toggle} />
          <SizingSection count={autoCount('sizing')} c={c} setCombinator={setCombinator} S={S} config={config} />
          <BacktestSection count={autoCount('backtest')} config={config} setConfig={setConfig} S={S} />
        </div><div className="gen-auto-column">
          <GenerationSection count={autoCount('generation')} c={c} setCombinator={setCombinator} S={S} />
          <FitnessSection count={autoCount('fitness')} config={config} setConfig={setConfig} S={S} showAdvanced={showAdvanced} setShowAdvanced={setShowAdvanced} />
        </div>
      </div>}

      {/* ── Tab: LLM ──────────────────────────────────────────────── */}
      {activeTab === 'llm' && <LLMConfigSection />}

      </div><aside className="gen-launch-review" aria-label="Revisión previa">
      <h2>Revisión previa</h2>
      <ExecutionSection execution={config.execution} onChange={execution => setConfig({ execution })} S={S} />
      {invalidExecution && <p role="alert">Ingresá una distancia de 0 a 1000 bps y una espera en segundos enteros positivos (máximo 18.446.744.073).</p>}
      {activeTab === 'llm' ? <><LLMLaunchPreflight onFidelityStatusChange={setFidelityStatus} />
        <section className="gen-rail-summary" aria-label="Resumen de lanzamiento">
          <h3>Ventanas {llmPreflight && <HelpPopover label="Ayuda: Ventanas de revisión"><p>Ventanas de la última revisión; pueden no corresponder a la configuración actual.</p></HelpPopover>}</h3>
          {llmPreflight && <p>Ventanas revisadas: pueden no corresponder a la configuración actual.</p>}
          <p>Rango solicitado: {config.date_from} → {config.date_to}</p>
          <p>Diseño: {llmPreflight?.design_window ? `${llmPreflight.design_window.date_from} → ${llmPreflight.design_window.date_to}` : 'Se determina al revisar'}</p>
          <p>Holdout · Replay: {llmPreflight?.holdout_window ? `${llmPreflight.holdout_window.date_from} → ${llmPreflight.holdout_window.date_to}` : 'Se determina al revisar'}</p>
          <h3>Techo de presupuesto</h3><p>${formatChangeValue(config.llm.max_budget_usd)} USD</p>
          <h3>Cambios respecto a los valores iniciales</h3>
          <ul>{changesFromDefault(config).map(({ field, initial, current }) => <li key={field}>{field}: {formatChangeValue(initial)} → {formatChangeValue(current)}</li>)}</ul>
          {changesFromDefault(config).length === 0 && <p>Sin cambios en la configuración.</p>}
        </section>
      </> : <div className="gen-rail-summary"><MinNotionalWarning config={config} /><h3>Orden de lanzamiento</h3><p>{hasRequiredModules ? '✓ General o Order Flow seleccionado' : '⚠ Selecciona General o Order Flow'}</p><p>Fechas: {config.date_from} → {config.date_to}</p><p>Capital: {formatAutoValue(config.initial_capital)} USDT</p><p>Modo: Cribado Nautilus · precise</p><p>Estrategias máximas: {formatChangeValue(c.max_strategies)}</p><p>Caché y gates: sin verificación previa en AUTO. <HelpPopover label="Ayuda: Caché y gates"><p>Caché y gates de fidelidad: sin verificación previa en AUTO.</p></HelpPopover></p><p>Depth no disponible en Cribado; requiere Replay. <HelpPopover label="Ayuda: Depth en Cribado"><p>Depth no está disponible en Cribado; requiere Replay fresco.</p></HelpPopover></p><p>Cribado aprox.; no aprueba, requiere Replay fresco. <HelpPopover label="Ayuda: Métricas de Cribado"><p>Cribado: métricas aproximadas; no aprueba estrategias. Los finalistas requieren Replay Nautilus fresco.</p></HelpPopover></p><h3>Cambios respecto a los valores iniciales</h3><ul>{autoChangesFromDefault(config).map(({ field, initial, current }) => <li key={field}>{field}: {formatAutoValue(initial)} → {formatAutoValue(current)}</li>)}</ul>{autoChangesFromDefault(config).length === 0 && <p>Sin cambios en la configuración.</p>}<a className="gen-auto-review-action" role="button" tabIndex={0} onClick={() => setAutoReviewed(true)} onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setAutoReviewed(true) } }}>Revisar</a>{autoReviewed && <p role="status">Revisión actualizada · sin verificación de caché. <HelpPopover label="Ayuda: Revisión AUTO"><p>Revisión previa actualizada · sin verificación de caché.</p></HelpPopover></p>}<button type="button" onClick={resetAuto}>Restablecer valores iniciales</button></div>}
      {!isRunning && loading && <p role="status" style={{ color: '#fbbf24', fontSize: 11 }}>Esperá a que termine la operación en curso.</p>}
      {!isRunning && activeTab === 'llm' && llmBriefMissing && <p style={{ color: '#fbbf24', fontSize: 11 }}>Completá el brief de estrategia para iniciar.</p>}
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
          className="gen-launch-primary"
          style={S.btnRun(invalidExecution || loading || (activeTab === 'auto' && !hasRequiredModules) || (activeTab === 'llm' && (llmBriefMissing || (llmPreflight != null && !llmPreflight.ready) || ['missing_or_stale', 'refreshing', 'failed'].includes(fidelityStatus))))}
          onClick={handleRun}
          disabled={invalidExecution || loading || (activeTab === 'auto' && !hasRequiredModules) || (activeTab === 'llm' && (llmBriefMissing || (llmPreflight != null && !llmPreflight.ready) || ['missing_or_stale', 'refreshing', 'failed'].includes(fidelityStatus)))}
        >
          {loading
            ? '...'
            : activeTab === 'llm'
            ? 'Lanzar búsqueda'
            : 'Lanzar búsqueda AUTO'}
        </button>
      )}
      </aside></div>
    </div>
  )
}
