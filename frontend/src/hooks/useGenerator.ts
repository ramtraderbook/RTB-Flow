/**
 * useGenerator — Zustand store + hook para el Generador de Estrategias (Paso 7)
 *
 * Provee:
 *   - Estado: status, progress, results, runHistory, config, loading, toast, sort, expanded
 *   - Acciones: startRun, stopRun, loadRun, loadHistory, deleteRun, saveStrategy, downloadYaml
 *   - Estado LLM: runType, llmHistory, llmProviders, llmModels, llmIterations, llmTopResults
 *   - Acciones LLM: startLLMRun, stopLLMRun, loadLLMHistory, loadLLMProviders, loadLLMModels
 *
 * El WS sync llega vía useWebSocket.js → useStore.js (generatorProgress).
 * Este hook se suscribe a ese campo y reacciona en useEffect del componente.
 */

import { create } from 'zustand'
import { useShallow } from 'zustand/react/shallow'

const API = '/api/generator'
const LS_KEY = 'rtbflow_active_llm_run_id'
const NOTIFICATION_SOUND_LS_KEY = 'rtbflow_generator_notification_sound_enabled'
export const STRATEGY_BRIEF_MAX_LENGTH = 4000
export const LLM_MILESTONE_ENDPOINT = '/llm/milestones'

export function orderMilestoneResults<T extends { rank?: number }>(rows: T[]): T[] {
  return [...rows].sort((left, right) => (left.rank ?? Number.MAX_SAFE_INTEGER) - (right.rank ?? Number.MAX_SAFE_INTEGER))
}

export function projectMilestoneResults(rows: any[]): any[] {
  return orderMilestoneResults(rows).map((row) => {
    const {
      fitness_score: _fitnessScore,
      metrics: _metrics,
      total_pnl: _totalPnl,
      financial_metrics: _financialMetrics,
      ...contentBound
    } = row
    return {
      ...contentBound,
      id: row.id ?? row.strategy_id,
      strategy_name: row.strategy_name ?? `Candidate #${row.rank ?? row.strategy_id}`,
    }
  })
}

function getDefaultNotificationSoundEnabled(): boolean {
  try {
    const stored = localStorage.getItem(NOTIFICATION_SOUND_LS_KEY)
    if (stored === 'true') return true
    if (stored === 'false') return false
  } catch {
    return true
  }
  return true
}

// ── Config por defecto ────────────────────────────────────────────────────────

export type RunExecution = {
  entry_order: 'market' | 'limit'
  entry_offset_bps: number | null
  entry_timeout_seconds: number | null
  tp_order: 'limit' | 'limit_post_only'
}

export const DEFAULT_RUN_EXECUTION: RunExecution = {
  entry_order: 'market', entry_offset_bps: 2, entry_timeout_seconds: 300, tp_order: 'limit_post_only',
}

export function validRunExecution(execution?: RunExecution) {
  if (execution?.entry_order !== 'limit') return true
  const { entry_offset_bps: offset, entry_timeout_seconds: timeout } = execution
  return offset != null && Number.isFinite(offset) && offset >= 0 && offset <= 1000 &&
    timeout != null && Number.isInteger(timeout) && timeout > 0 && timeout <= 18446744073
}

export function runExecutionRequest(execution?: RunExecution) {
  return execution?.entry_order === 'limit' ? { execution } : {}
}

export const DEFAULT_CONFIG = {
  mode: 'auto',
  manual_yaml: '',
  combinator: {
    modules: ['orderflow'],
    num_indicators: [2, 3],
    direction: 'LONG',
    timeframes: ['5m', '15m'],
    allowed_market_modes: ['TRENDING_BULLISH', 'RANGE'],
    backtest_mode: 'precise',
    sl_range: [0.3, 0.8],
    sl_step: 0.1,
    tp_type: 'rr_ratio',
    tp1_range: [2.0, 3.5],
    tp2_range: [2.0, 3.5],
    max_hold_range: [1200, 3600],
    trailing_enabled: true,
    trailing_type: 'structure',
    max_strategies: 50,
    // Position Sizing
    sizing_mode: 'convergence',       // 'convergence' | 'fixed_usd'
    base_pct: 5.0,
    per_extra_optional: 2.0,
    max_pct: 10.0,
    // 250: el Replay redondea a 0.001 BTC y exige >= 100 USDT de nocional (Binance).
    fixed_usd_amount: 250.0,
  },
  date_from: '2025-10-01',
  date_to: '2026-04-10',
  initial_capital: 1000,
  leverage: 1,
  slippage_pct: 0.01,
  taker_fee: 0.00055,
  maker_fee: 0.00020,
  screening_gates: { min_trades_floor: 5, min_trades_per_day: 0.15, max_trades_per_day: 30, min_active_bucket_pct: 0.30 } as {
    min_trades_floor: number; min_trades_per_day: number; max_trades_per_day: number
    min_active_bucket_pct: number; prefilter_min_pf?: number
  },
  min_profit_factor: 1.0,
  max_drawdown_pct: 15.0,
  min_trades: 30,
  // Off by default (owner, 2026-11-12): only the filters the operator turns on act.
  min_win_rate: 0,
  max_consecutive_losses: 15,
  min_avg_trade_pnl: 0.0,
  min_avg_trade_pnl_enabled: false,
  // 100 = off. Stagnation counts equity observations without a new high,
  // including partial closes; it is not elapsed time.
  max_stagnation_pct: 100.0,
  notification_sound_enabled: getDefaultNotificationSoundEnabled(),
  seed: null as number | null,
  shuffle: true,
  llm: {
    strategy_brief: '',
    launch_lane: 'milestone',
    // A/B winner (docs/generator_evals/AB_RESULTS_SUMMARY.md): v2 system prompt by default.
    features: { system_prompt_v2_v1: true } as Record<string, boolean>,
    direction: 'LONG',
    trigger_timeframes: ['5m', '15m', '1h'],
    context_timeframes: ['4h', '1D'],
    backtest_mode: 'precise',
    max_iterations: 25,
    label: '',
    initial_capital: 1000,
    leverage: 1,
    sizing_mode: 'fixed_usd',
    // 250, no 100: con 100 USD el Replay Nautilus rechaza todas las entradas
    // (0.001 BTC queda por debajo del minimo de 100 USDT de Binance).
    sizing_params: { fixed_usd_amount: 250 },
    exit_constraints: {
      sl_range: [1.0, 1.5],
      tp1_range: [1.5, 3.0],
      tp2_range: [2.5, 5.0],
      trailing_types: ['breakeven', 'structure'],
      max_hold_range: [7200, 43200],
      tp1_close_range: [50.0, 100.0],
      exit_on_exhaustion: 'deny',
      context_invalidation: 'deny',
    },
    // WR, average PnL and payout start OFF (0): since these filters now eliminate in
    // Cribado and decide the Replay approval, only what the operator turns on acts.
    // Average PnL has an explicit switch: zero alone is still a breakeven floor.
    // max_stagnation 100 = off: equity observations include partial closes,
    // so any lower value can be stricter than it looks.
    fitness_targets: { min_pf: 1.0, max_dd: 25.0, min_trades: 10, min_win_rate: 0, max_consec_loss: 15, min_avg_pnl: 0, min_avg_pnl_enabled: false, max_stagnation: 100.0, min_payout: 0 },
    indicator_filters: { modules: ['general', 'orderflow', 'technical'], families: null as string[] | null, exclude: [] as string[], ...({} as { exclude_families?: string[] }) },
    composition: { enabled: false, required_modules: [] as string[], required_indicator_patterns: [] as string[], forbidden_indicator_patterns: [] as string[] },
    // Default del owner (2026-11-18): DeepSeek V4.1 Flash vía OpenCode Zen.
    provider: 'opencode_zen',
    model: 'deepseek-v4.1-flash',
    // Temperatura: por default usa adaptativa (controlada por backend).
    // Si temperature_override=true, se respeta el valor literal de `temperature`.
    temperature: 0.7,
    temperature_override: false,
    max_tokens: 8192,  // tuning interno, no expuesto en UI
    response_format: 'yaml_strategy',
    target_passed: 3,
    max_budget_usd: 5.0,
    max_consecutive_failures: 12,
    no_improvement_patience: 15,
    enforce_diversity: true,
    // Memoria de runs anteriores (Nivel 1: winners, Nivel 2: lecciones agregadas)
    use_memory: false,
    memory_top_n: 5,
    memory_mode: 'off',  // 'off' | 'winners' | 'lessons' | 'both'
    // Arquetipos habilitados para round-robin. null = todos los canónicos.
    enabled_archetypes: null as string[] | null,
    dry_run: false,
    // Carril clásico: modo del planificador y crítico LLM consultivo (sólo OpenAI).
    planner_mode: 'separate' as 'separate' | 'embedded',
    critic_llm: false,
  },
}

// MARKET is implicit in the default config; only an explicit selection adds execution state.
export type GeneratorConfig = typeof DEFAULT_CONFIG & { execution?: RunExecution }

export const supportsLLMCritic = (provider: string) => provider === 'openai' || provider === 'anthropic'

export function buildLLMRunBody(config: GeneratorConfig) {
  const llm = config.llm
  const requiredPatterns = llm.composition?.required_indicator_patterns.map(pattern => pattern.trim()).filter(Boolean) ?? []
  const forbiddenPatterns = llm.composition?.forbidden_indicator_patterns.map(pattern => pattern.trim()).filter(Boolean) ?? []
  const classic = llm.launch_lane === 'classic'
  const featureNames = ['exploration_progress_v1', 'memory_evidence_tiers_v1', 'hypothesis_planner_v1',
    'structured_strategy_draft_v1', 'hypothesis_critic_v1', 'research_record_v1', 'quality_dashboard_v1', 'system_prompt_v2_v1']
  const selected = Object.fromEntries(featureNames.filter((name) => llm.features?.[name] === true).map((name) => [name, true]))
  return {
    ...(classic && Object.keys(selected).length ? { generator_features: selected } : {}),
    // Milestone accepts only the v2 prompt flag; the other features stay classic-only.
    ...(!classic && selected.system_prompt_v2_v1 ? { generator_features: { system_prompt_v2_v1: true } } : {}),
    strategy_brief: llm.strategy_brief,
    run_config: {
      direction: llm.direction,
      trigger_timeframes: llm.trigger_timeframes,
      context_timeframes: llm.context_timeframes,
      backtest_mode: 'precise',
      date_from: config.date_from,
      date_to: config.date_to,
      max_iterations: llm.max_iterations,
      ...(llm.label ? { label: llm.label } : {}),
      initial_capital: llm.initial_capital,
      leverage: llm.leverage,
      sizing_mode: llm.sizing_mode,
      sizing_params: llm.sizing_params,
      exit_constraints: llm.exit_constraints,
      fitness_targets: llm.fitness_targets,
      screening_gates: config.screening_gates,
      ...runExecutionRequest(config.execution),
      indicator_filters: llm.indicator_filters,
      ...(llm.composition?.enabled && (llm.composition.required_modules.length || requiredPatterns.length || forbiddenPatterns.length) ? { composition: {
        required_modules: llm.composition.required_modules,
        required_indicator_patterns: requiredPatterns,
        forbidden_indicator_patterns: forbiddenPatterns,
      } } : {}),
      use_memory: !!llm.use_memory,
      memory_top_n: llm.memory_top_n ?? 5,
      memory_mode: llm.memory_mode ?? 'off',
      enabled_archetypes: Array.isArray(llm.enabled_archetypes) && llm.enabled_archetypes.length > 0
        ? llm.enabled_archetypes
        : null,
    },
    designer: {
      // embedded exige el borrador estructurado: la ficha viaja en la misma respuesta tipada.
      ...(classic && selected.hypothesis_planner_v1
        ? { planner_mode: llm.planner_mode === 'embedded' && selected.structured_strategy_draft_v1 ? 'embedded' : 'separate' }
        : {}),
      // Crítico LLM consultivo: requiere el crítico causal y OpenAI (único proveedor verificado).
      ...(classic && selected.hypothesis_critic_v1 && llm.critic_llm === true && supportsLLMCritic(llm.provider)
        ? { critic_mode: 'llm' }
        : {}),
      provider: llm.provider,
      model: llm.model || null,
      temperature: llm.temperature,
      temperature_override: !!llm.temperature_override,
      max_tokens: llm.max_tokens,
      response_format: llm.response_format,
      target_passed: llm.target_passed,
      max_budget_usd: llm.max_budget_usd,
      max_consecutive_failures: llm.max_consecutive_failures,
      no_improvement_patience: llm.no_improvement_patience,
      dry_run: false,
    },
  }
}

async function requestLLMPreflight(config: GeneratorConfig) {
  const response = await fetch(`${API}/llm/preflight${config.llm.launch_lane === 'classic' ? '?lane=classic' : ''}`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(buildLLMRunBody(config)),
  })
  const report = await response.json()
  if (!response.ok) {
    const detail = report.detail
    const message = Array.isArray(detail)
      ? detail.map((item: any) => `${Array.isArray(item.loc) ? item.loc.filter((part: string) => part !== 'body').join('.') : 'campo'}: ${item.msg}`).join('; ')
      : typeof detail === 'string' ? detail : JSON.stringify(detail || `HTTP ${response.status}`)
    throw new Error(message)
  }
  return report
}

function preflightFailure(report: any): string | null {
  if (report.ready === true && report.cache?.ready === true
      && report.provider?.configured === true && report.provider?.model_available === true) return null
  if (report.cache?.ready === false) return `Cache no disponible: ${report.cache.missing_dates?.join(', ') || report.cache.message || report.cache.error || 'cobertura no verificada'}`
  if (report.provider?.configured === false) return 'El proveedor no tiene una clave API configurada.'
  if (report.provider?.model_available === false) return 'El modelo no está disponible en el catálogo del proveedor.'
  const launch = report.launch
  if (launch?.milestone_configured === false) return 'La validación fresca no está configurada en el backend (RTB_FIDELITY_GATES_SUMMARY).'
  if (launch?.engine_available === false) return `Motor Nautilus no disponible: ${launch.engine_message || 'entorno no configurado'}`
  if (launch?.run_in_progress) return `Ya hay un run en curso: ${launch.run_in_progress}. Detenelo antes de iniciar otro.`
  if (Array.isArray(launch?.config_errors) && launch.config_errors.length > 0) return `Configuración inválida: ${launch.config_errors.join('; ')}`
  return 'No se pudo verificar la preparación del generador.'
}

// ── Store ─────────────────────────────────────────────────────────────────────

export interface GeneratorStoreState {
  // Estado de ejecución
  status: string          // 'idle'|'generating'|'backtesting'|'paused'|'completed'|'stopped'|'error'
  progress: any            // GeneratorProgress dict del backend
  runId: string | null
  runType: string | null   // 'auto' | 'manual' | 'llm' | null

  // Resultados del run actual o seleccionado
  results: any[]            // estrategias que pasaron filtros
  allResults: any[]         // todas las evaluadas

  // Historial de runs
  runHistory: any[]
  selectedRunId: string | null

  // Config del formulario
  config: GeneratorConfig

  // UI state
  loading: boolean
  error: string | null
  toast: { msg: string; type: 'success' | 'error' | 'info' } | null
  sortKey: string
  sortDir: 'asc' | 'desc'
  expandedId: any            // strategy id expandido en la tabla
  showAllResults: boolean    // mostrar todas o solo las que pasaron

  // Estado LLM
  llmHistory: any[]
  llmProviders: any[]
  llmModels: Record<string, any[]>           // { [provider]: [model1, model2, ...] }
  llmIterations: any[]
  llmTopResults: any[]
  llmLoadingProviders: boolean
  llmLoadingModels: boolean
  llmIterationsError: string | null
  llmPreflight: any | null

  // Timestamp de inicio del run activo (epoch ms) — usado para cronómetro client-side
  activeRunStartTs: number | null

  // ── Acciones UI ──────────────────────────────────────────────────────────
  setConfig: (partial: Record<string, any>) => void
  setCombinator: (partial: Record<string, any>) => void
  setLLMConfig: (partial: Record<string, any>) => void
  setSort: (key: string) => void
  setExpanded: (id: any) => void
  setShowAllResults: (v: boolean) => void
  showToast: (msg: string, type?: 'success' | 'error' | 'info') => void
  clearResults: () => void

  // ── Sync con WebSocket ─────────────────────────────────────────────────
  syncProgress: (data: any) => void

  // ── API calls ────────────────────────────────────────────────────────────
  startRun: (config: any) => Promise<void>
  stopRun: () => Promise<void>
  pauseRun: () => Promise<void>
  resumeRun: () => Promise<void>
  loadRun: (runId: string) => Promise<void>
  loadStatus: () => Promise<void>
  loadHistory: () => Promise<void>
  deleteRun: (runId: string) => Promise<void>
  saveStrategy: (strategyId: any, strategyName?: string) => Promise<void>
  downloadYaml: (strategyId: any, strategyName?: string) => Promise<void>

  // ── Acciones LLM ─────────────────────────────────────────────────────────
  selectLLMRun: (runId: string) => void
  loadLLMProviders: () => Promise<void>
  loadLLMModels: (provider: string) => Promise<void>
  preflightLLMRun: () => Promise<void>
  startLLMRun: () => Promise<void>
  stopLLMRun: (runId?: string) => Promise<void>
  loadLLMHistory: () => Promise<void>
  loadLLMIterations: (runId: string) => Promise<void>
  loadLLMTop: (runId: string, limit?: number) => Promise<void>
}

let preflightRevision = 0

export const useGeneratorStore = create<GeneratorStoreState>((set, get) => ({
  // Estado de ejecución
  status: 'idle',
  progress: null,
  runId: null,
  runType: null,

  // Resultados del run actual o seleccionado
  results: [],
  allResults: [],

  // Historial de runs
  runHistory: [],
  selectedRunId: null,

  // Config del formulario
  config: { ...DEFAULT_CONFIG },

  // UI state
  loading: false,
  error: null,
  toast: null,
  sortKey: 'rank',
  sortDir: 'asc',
  expandedId: null,
  showAllResults: false,

  // Estado LLM
  llmHistory: [],
  llmProviders: [],
  llmModels: {},
  llmIterations: [],
  llmTopResults: [],
  llmLoadingProviders: false,
  llmLoadingModels: false,
  llmIterationsError: null,
  llmPreflight: null,

  // Timestamp de inicio del run activo (epoch ms) — usado para cronómetro client-side
  activeRunStartTs: null,

  // ── Acciones UI ──────────────────────────────────────────────────────────

  setConfig: (partial) => {
    if (Object.hasOwn(partial, 'notification_sound_enabled')) {
      try {
        localStorage.setItem(NOTIFICATION_SOUND_LS_KEY, String(!!partial.notification_sound_enabled))
      } catch {
        void 0
      }
    }
    set((s) => {
      const config: GeneratorConfig = { ...s.config, ...partial }
      if (Object.hasOwn(partial, 'execution') && config.execution === undefined) delete config.execution
      const changed = config.llm.launch_lane !== s.config.llm.launch_lane || JSON.stringify(buildLLMRunBody(config)) !== JSON.stringify(buildLLMRunBody(s.config))
      if (changed) preflightRevision++
      return { config, llmPreflight: changed ? null : s.llmPreflight }
    })
  },

  setCombinator: (partial) =>
    set((s) => ({
      config: { ...s.config, combinator: { ...s.config.combinator, ...partial } },
    })),

  setLLMConfig: (partial) =>
    set((s) => {
      const config = { ...s.config, llm: { ...s.config.llm, ...partial } }
      const changed = config.llm.launch_lane !== s.config.llm.launch_lane || JSON.stringify(buildLLMRunBody(config)) !== JSON.stringify(buildLLMRunBody(s.config))
      if (changed) preflightRevision++
      return { config, llmPreflight: changed ? null : s.llmPreflight }
    }),

  setSort: (key) =>
    set((s) => ({
      sortDir: s.sortKey === key ? (s.sortDir === 'desc' ? 'asc' : 'desc') : 'desc',
      sortKey: key,
    })),

  setExpanded: (id) =>
    set((s) => ({ expandedId: s.expandedId === id ? null : id })),

  setShowAllResults: (v) => set({ showAllResults: v }),

  showToast: (msg, type = 'success') => {
    set({ toast: { msg, type } })
    setTimeout(() => set({ toast: null }), 4000)
  },

  clearResults: () =>
    set({ results: [], allResults: [], progress: null, status: 'idle', runId: null, expandedId: null }),

  // ── Sync con WebSocket (llamado desde useWebSocket.js vía useStore) ───────

  syncProgress: (data) => {
    const current = get()
    // A delayed websocket snapshot from another run cannot replace a live selection.
    if (current.runId && data.run_id !== current.runId &&
        ['started', 'generating', 'backtesting', 'paused', 'running'].includes(current.status)) return
    // Milestone identity comes from the launch/active endpoint, not the generic LLM DTO.
    if (current.runType === 'milestone' && data.run_id === current.runId) data = { ...data, run_type: 'milestone' }
    // The durable server DTO outranks a historical run-id naming convention.
    let runType = data.run_type || get().runType
    if (!data.run_type && data.run_id && data.run_id !== get().runId) {
      if (data.run_id.startsWith('llm_')) runType = 'llm'
      else if (data.run_id.startsWith('gen_manual_')) runType = 'manual'
      else if (data.run_id.startsWith('gen_')) runType = 'auto'
    }
    const TERMINAL = ['completed', 'stopped', 'failed', 'error', 'interrupted']
    const isTerminal = TERMINAL.includes(data.status)
    set({
      status: data.status,
      progress: data,
      runId: data.run_id,
      runType,
      // Limpiar timestamp de inicio cuando el run termina
      ...(isTerminal ? { activeRunStartTs: null } : {}),
    })
    if (isTerminal) {
      try { localStorage.removeItem(LS_KEY) } catch (_) { /* ignore */ }
      if (runType === 'milestone') {
        const runId = data.run_id
        void (async () => {
          try {
            const res = await fetch(`${API}${LLM_MILESTONE_ENDPOINT}/${runId}`)
            if (!res.ok) throw new Error(`HTTP ${res.status}`)
            const milestone = await res.json()
            if (get().runId !== runId || get().runType !== 'milestone') return
            const rows = projectMilestoneResults(milestone.shortlist || [])
            set({ results: rows, allResults: rows, llmTopResults: rows, selectedRunId: runId })
          } catch (err: any) {
            if (get().runId === runId && get().runType === 'milestone') set({ error: `No se pudo cargar el milestone: ${err.message}` })
          }
        })()
        get().loadHistory()
      } else if (runType === 'llm') {
        get().loadLLMIterations(data.run_id)
        get().loadLLMTop(data.run_id)
        get().loadLLMHistory()
      } else {
        get().loadRun(data.run_id)
        get().loadHistory()
      }
    }
  },

  // ── API calls ─────────────────────────────────────────────────────────────

  startRun: async (config) => {
    // Validación de rango de fechas antes del POST.
    const _df = (config || {}).date_from || ''
    const _dt = (config || {}).date_to || ''
    if (_df && _dt) {
      const _d0 = new Date(_df)
      const _d1 = new Date(_dt)
      if (!isNaN(_d0.getTime()) && !isNaN(_d1.getTime()) && _d0 >= _d1) {
        const _msg = `Rango de fechas inválido: desde (${_df}) debe ser anterior a hasta (${_dt}).`
        set({ error: _msg, status: 'error' })
        get().showToast(_msg, 'error')
        return
      }
    }
    set({ loading: true, error: null, results: [], allResults: [], expandedId: null })
    try {
      const res = await fetch(`${API}/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(config),
      })
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
      // Progreso optimista: limpia estado anterior y muestra actividad inmediata
      // mientras el WebSocket trae el primer update real del backend.
      const optimisticProgress = {
        run_id: data.run_id,
        status: 'generating',
        total_strategies: data.total_strategies || 0,
        tested: 0,
        passed: 0,
        failed: 0,
        current_strategy: 'Preparando generación...',
        elapsed_seconds: 0,
        estimated_remaining_seconds: 0,
      }
      set({ runId: data.run_id, status: 'generating', runType: 'auto', progress: optimisticProgress })
      get().showToast(`Run iniciado: ${data.total_strategies} estrategias a testear`, 'info')
    } catch (err: any) {
      set({ error: err.message, status: 'error' })
      get().showToast(err.message, 'error')
    } finally {
      set({ loading: false })
    }
  },

  stopRun: async () => {
    const { runId, runType } = get()
    if (!runId) return
    if (runType === 'llm' || runType === 'milestone') {
      await get().stopLLMRun(runId)
      return
    }
    try {
      await fetch(`${API}/stop`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ run_id: runId }),
      })
      get().showToast('Stop solicitado — esperando que termine la estrategia actual...', 'info')
    } catch (err) {
      console.error('[Generator] Error al detener run:', err)
    }
  },

  pauseRun: async () => {
    const { runId, runType } = get()
    if (!runId) return
    if (runType === 'llm') {
      try {
        await fetch(`${API}/llm/runs/${runId}/pause`, { method: 'POST' })
        set({ status: 'paused' })
        get().showToast('Pause solicitado — se pausará al terminar la iteración actual', 'info')
      } catch (err) {
        console.error('[Generator] Error al pausar run LLM:', err)
        get().showToast('Error al solicitar pause', 'error')
      }
      return
    }
    try {
      const res = await fetch(`${API}/pause`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ run_id: runId }),
      })
      if (!res.ok) {
        const data = await res.json().catch(() => ({}))
        throw new Error(data.detail || `HTTP ${res.status}`)
      }
      get().showToast('Pause solicitado — se pausará al terminar la estrategia actual', 'info')
    } catch (err: any) {
      console.error('[Generator] Error al pausar run:', err)
      get().showToast(err.message || 'Error al solicitar pause', 'error')
    }
  },

  resumeRun: async () => {
    const { runId, runType } = get()
    if (!runId) return
    if (runType === 'llm') {
      try {
        await fetch(`${API}/llm/runs/${runId}/resume`, { method: 'POST' })
        set({ status: 'generating' })
        get().showToast('Reanudando generación LLM...', 'success')
      } catch (err) {
        console.error('[Generator] Error al reanudar run LLM:', err)
        get().showToast('Error al reanudar', 'error')
      }
      return
    }
    try {
      const res = await fetch(`${API}/resume`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ run_id: runId }),
      })
      if (!res.ok) {
        const data = await res.json().catch(() => ({}))
        throw new Error(data.detail || `HTTP ${res.status}`)
      }
      get().showToast('Reanudando generación...', 'success')
    } catch (err: any) {
      console.error('[Generator] Error al reanudar run:', err)
      get().showToast(err.message || 'Error al reanudar', 'error')
    }
  },

  loadRun: async (runId) => {
    set({ loading: true })
    try {
      const res = await fetch(`${API}/runs/${runId}/strategies?passed_only=false`)
      if (!res.ok) throw new Error('Run no encontrado')
      const strategies = await res.json()
      const passed = strategies.filter((s: any) => s.passes_filters === 1)
      // En modo manual siempre mostramos todas las estrategias evaluadas
      // (el objetivo es analizar, no filtrar). En auto/llm solo las que pasaron.
      const isManual = get().runType === 'manual'
      set({
        results: isManual ? strategies : passed,
        allResults: strategies,
        selectedRunId: runId,
      })
    } catch (err: any) {
      set({ error: err.message })
    } finally {
      set({ loading: false })
    }
  },

  loadStatus: async () => {
    // 1. Recuperar candidato de localStorage
    let lsRunId = null
    try { lsRunId = localStorage.getItem(LS_KEY) } catch (_) { /* ignore */ }

    // 2. Consultar fuente de verdad: /api/generator/llm/runs/active
    let backendActive = false
    let backendRunId = null
    let backendStatus = null
    let backendMilestoneState = null
    try {
      const res = await fetch(`${API}/llm/runs/active`)
      if (res.ok) {
        const data = await res.json()
        backendActive = data.active === true
        backendRunId = data.run_id || null
        backendStatus = data.status || null
        backendMilestoneState = data.milestone_state || null
        if (data.run_type === 'milestone') backendStatus = `milestone:${backendStatus}`
      }
    } catch (_) { /* ignore */ }

    // An inactive milestone cannot displace an AUTO selection, but general status
    // may still have fresh progress for that selection.
    const current = get()
    const preserveAuto = !backendActive && current.runType === 'auto' && !!current.runId

    const backendIsMilestone = String(backendStatus).startsWith('milestone:')
    if (backendRunId && backendIsMilestone && !preserveAuto) {
      const milestoneState = backendMilestoneState || String(backendStatus).slice('milestone:'.length)
      const completed = ['VALIDATED', 'COMPLETED_NO_VALIDATED_CANDIDATE'].includes(milestoneState)
      if (backendActive) { try { localStorage.setItem(LS_KEY, backendRunId) } catch (_) { /* ignore */ } }
      set({
        // Un milestone no terminal sin proceso vivo se muestra detenido (no bloquea la UI).
        status: completed ? 'completed' : milestoneState === 'FAILED' ? 'error' : backendActive ? 'generating' : 'stopped',
        runId: backendRunId,
        selectedRunId: backendRunId,
        runType: 'milestone',
        progress: null,
        results: [],
        allResults: [],
        llmTopResults: [],
        llmIterations: [],
        activeRunStartTs: backendActive ? Date.now() : null,
      })
      return
    }

    if (backendActive && backendRunId) {
      // Backend confirma run en progreso → restaurar estado
      // Nota: no tenemos el timestamp exacto de inicio, pero al menos marcamos que hay uno activo
      try { localStorage.setItem(LS_KEY, backendRunId) } catch (_) { /* ignore */ }
      set({
        status: backendStatus === 'paused' ? 'paused' : 'generating',
        runId: backendRunId,
        selectedRunId: backendRunId,
        runType: String(backendStatus).startsWith('milestone:') ? 'milestone' : 'llm',
        progress: null,
        activeRunStartTs: Date.now(), // aprox — no tenemos el ts real tras reload
      })
      return
    }

    // 3. Backend dice no hay run LLM activo → limpiar localStorage
    if (lsRunId) {
      try { localStorage.removeItem(LS_KEY) } catch (_) { /* ignore */ }
    }

    // 4. Fallback: consultar status general (para runs auto/manual activos)
    try {
      const beforeStatus = get()
      const res = await fetch(`${API}/status`)
      if (!res.ok) return
      const data = await res.json()
      const now = get()
      if (now.runType === 'auto' && now.runId) {
        // Ignore responses initiated before this selection or superseded by progress.
        if (beforeStatus.runId !== now.runId || beforeStatus.runType !== 'auto' ||
            beforeStatus.progress !== now.progress || data.progress?.run_id !== now.runId ||
            !['running', 'backtesting', 'paused', 'generating'].includes(data.status)) return
      }
      const ACTIVE_STATUSES = ['running', 'backtesting', 'paused', 'generating']
      if (ACTIVE_STATUSES.includes(data.status) && data.progress) {
        const p = data.progress
        const rid = p.run_id || null
        let runType = null
        if (rid) {
          if (rid.startsWith('llm_')) runType = 'llm'
          else if (rid.startsWith('gen_manual_')) runType = 'manual'
          else if (rid.startsWith('gen_')) runType = 'auto'
        }
        set({
          status: p.status || 'generating',
          progress: p,
          runId: rid,
          runType,
        })
      } else {
        // Backend no tiene run activo — limpiar estado completo
        set({ status: 'idle', progress: null, runId: null, runType: null, results: [], allResults: [] })
      }
    } catch (err) {
      console.error('[Generator] Error al recuperar status:', err)
    }
  },

  loadHistory: async () => {
    try {
      const res = await fetch(`${API}/runs?limit=20`)
      if (!res.ok) return
      const runs = await res.json()
      set({ runHistory: runs })
    } catch (err) {
      console.error('[Generator] Error cargando historial:', err)
    }
  },

  deleteRun: async (runId) => {
    try {
      const res = await fetch(`${API}/runs/${runId}`, { method: 'DELETE' })
      if (!res.ok) {
        const d = await res.json()
        throw new Error(d.detail || 'No se pudo eliminar')
      }
      set((s) => ({
        runHistory: s.runHistory.filter((r: any) => r.run_id !== runId),
        ...(s.selectedRunId === runId ? { selectedRunId: null, results: [], allResults: [] } : {}),
      }))
      get().showToast('Run eliminado', 'success')
    } catch (err: any) {
      get().showToast(err.message, 'error')
    }
  },

  saveStrategy: async (strategyId, _strategyName) => {
    try {
      const res = await fetch(`${API}/strategies/${strategyId}/save`, { method: 'POST' })
      const data = await res.json()
      if (!res.ok) {
        const detail = data.detail
        throw new Error(typeof detail === 'string' ? detail : detail?.message || detail?.error || 'No se pudo guardar')
      }
      get().showToast(`Guardado en produccion: ${data.path}`, 'success')
    } catch (err: any) {
      get().showToast(err.message, 'error')
    }
  },

  downloadYaml: async (strategyId, strategyName) => {
    try {
      const res = await fetch(`${API}/strategies/${strategyId}/yaml`)
      if (!res.ok) throw new Error('No se pudo descargar')
      const text = await res.text()
      const blob = new Blob([text], { type: 'text/yaml' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `${strategyName || `strategy_${strategyId}`}.yaml`
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
    } catch (err: any) {
      get().showToast(err.message, 'error')
    }
  },

  // ── Acciones LLM ─────────────────────────────────────────────────────────

  selectLLMRun: (runId) => {
    set({ selectedRunId: runId, runId, runType: 'llm' })
    get().loadLLMIterations(runId)
    get().loadLLMTop(runId, 5)
  },

  loadLLMProviders: async () => {
    set({ llmLoadingProviders: true })
    try {
      const res = await fetch(`${API}/llm/providers`)
      if (!res.ok) return
      const data = await res.json()
      // El endpoint devuelve objetos {provider, name, configured, ...}; extraer solo el string del nombre
      const providers = (data.providers || []).map((p: any) =>
        typeof p === 'string' ? p : p.provider
      )
      set({ llmProviders: providers })
    } catch (err) {
      console.error('[Generator] Error cargando providers:', err)
    } finally {
      set({ llmLoadingProviders: false })
    }
  },

  loadLLMModels: async (provider) => {
    // Cache: si ya tenemos modelos para este provider, no volver a pedir
    const cached = get().llmModels[provider]
    if (cached && cached.length > 0) return
    set({ llmLoadingModels: true })
    try {
      const res = await fetch(`${API}/llm/models?provider=${encodeURIComponent(provider)}`)
      if (!res.ok) return
      const data = await res.json()
      // El endpoint devuelve objetos {model, provider, family, ...}; extraer solo el string del modelo
      // Exclude retired models while retaining all active catalog models.
      const models = (data.models || [])
        .filter((m: any) => typeof m === 'string' || m.deprecated !== true)
        .map((m: any) => (typeof m === 'string' ? m : m.model))
      set((s) => ({ llmModels: { ...s.llmModels, [provider]: models } }))
    } catch (err) {
      console.error('[Generator] Error cargando modelos:', err)
    } finally {
      set({ llmLoadingModels: false })
    }
  },

  preflightLLMRun: async () => {
    const config = get().config
    const revision = ++preflightRevision
    const isCurrent = () => preflightRevision === revision
    set({ loading: true, error: null, llmPreflight: null })
    try {
      const report = await requestLLMPreflight(config)
      if (isCurrent()) set({ llmPreflight: report, error: preflightFailure(report) })
    } catch (err: any) {
      if (isCurrent()) set({ error: err.message })
    } finally {
      set({ loading: false })
    }
  },

  startLLMRun: async () => {
    const { config } = get()
    const llm = config.llm
    if (!llm.strategy_brief.trim()) {
      const msg = 'Strategy brief is required before starting an LLM run.'
      set({ error: msg, status: 'error' })
      get().showToast(msg, 'error')
      return
    }

    // Validación de rango de fechas antes del POST — evita gastar tokens en runs inválidos.
    const _df = config.date_from || ''
    const _dt = config.date_to || ''
    if (_df && _dt) {
      const _d0 = new Date(_df)
      const _d1 = new Date(_dt)
      if (isNaN(_d0.getTime()) || isNaN(_d1.getTime())) {
        const _msg = `Fecha inválida: date_from="${_df}" o date_to="${_dt}" no es una fecha YYYY-MM-DD válida.`
        set({ error: _msg, status: 'error' })
        get().showToast(_msg, 'error')
        return
      }
      if (_d0 >= _d1) {
        const _msg = `Rango de fechas inválido: desde (${_df}) debe ser anterior a hasta (${_dt}).`
        set({ error: _msg, status: 'error' })
        get().showToast(_msg, 'error')
        return
      }
    }

    const revision = ++preflightRevision
    set({ loading: true, error: null, llmPreflight: null })
    try {
      const report = await requestLLMPreflight(config)
      if (revision !== preflightRevision) throw new Error('La configuración cambió durante la revisión; revisá nuevamente.')
      set({ llmPreflight: report })
      const failure = preflightFailure(report)
      if (failure) throw new Error(failure)
      set({ llmIterations: [], llmTopResults: [], expandedId: null, activeRunStartTs: Date.now() })
      const body = buildLLMRunBody(config)
      const isClassic = llm.launch_lane === 'classic'
      const res = await fetch(`${API}${isClassic ? '/llm/runs' : LLM_MILESTONE_ENDPOINT}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
      set({ runId: data.run_id, selectedRunId: data.run_id, status: 'generating', runType: isClassic ? 'llm' : 'milestone', progress: null, results: [], allResults: [] })
      try { localStorage.setItem(LS_KEY, data.run_id) } catch (_) { /* ignore */ }
      get().showToast(`LLM run iniciado: ${data.run_id}`, 'info')
    } catch (err: any) {
      set({ error: err.message, status: 'error', activeRunStartTs: null })
      get().showToast(err.message, 'error')
    } finally {
      set({ loading: false })
    }
  },

  stopLLMRun: async (runId) => {
    const rid = runId || get().runId
    if (!rid) return
    try {
      const res = await fetch(`${API}/llm/runs/${rid}/stop`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ run_id: rid }),
      })
      if (!res.ok) {
        const d = await res.json()
        throw new Error(d.detail || 'Error al detener')
      }
      get().showToast('LLM run detenido', 'info')
    } catch (err: any) {
      get().showToast(err.message, 'error')
    }
  },

  loadLLMHistory: async () => {
    try {
      const res = await fetch(`${API}/llm/runs?limit=20`)
      if (!res.ok) return
      const runs = await res.json()
      set({ llmHistory: runs })
    } catch (err) {
      console.error('[Generator] Error cargando historial LLM:', err)
    }
  },

  loadLLMIterations: async (runId) => {
    try {
      const res = await fetch(`${API}/llm/runs/${runId}/iterations`)
      if (get().runId && get().runId !== runId) return
      if (!res.ok) {
        set({ llmIterationsError: `No se pudieron cargar las iteraciones (HTTP ${res.status}).` })
        return
      }
      const data = await res.json()
      if (get().runId && get().runId !== runId) return
      set({ llmIterations: data, llmIterationsError: null })
    } catch (err) {
      if (get().runId && get().runId !== runId) return
      console.error('[Generator] Error cargando iteraciones LLM:', err)
      set({ llmIterationsError: 'No se pudieron cargar las iteraciones (sin conexión con el backend).' })
    }
  },

  loadLLMTop: async (runId, limit = 5) => {
    try {
      const res = await fetch(`${API}/llm/runs/${runId}/top?limit=${limit}`)
      if (!res.ok) return
      const data = await res.json()
      set({ llmTopResults: data })
    } catch (err) {
      console.error('[Generator] Error cargando top LLM:', err)
    }
  },
}))

// ── Hook por defecto ──────────────────────────────────────────────────────────
// Selecciona solo los campos de estado (no las funciones — son referencias estables).
// Esto evita re-renders cuando otros campos del store cambian sin afectar a estos.
// useShallow hace comparación shallow de cada campo del objeto retornado.

export default function useGenerator() {
  return useGeneratorStore(
    useShallow((s) => ({
      // Estado de ejecución
      status:       s.status,
      progress:     s.progress,
      runId:        s.runId,
      runType:      s.runType,
      // Resultados
      results:      s.results,
      allResults:   s.allResults,
      // Historial
      runHistory:   s.runHistory,
      selectedRunId: s.selectedRunId,
      // Config
      config:       s.config,
      // UI
      loading:      s.loading,
      error:        s.error,
      toast:        s.toast,
      sortKey:      s.sortKey,
      sortDir:      s.sortDir,
      expandedId:   s.expandedId,
      showAllResults: s.showAllResults,
      // Estado LLM
      llmHistory:          s.llmHistory,
      llmProviders:        s.llmProviders,
      llmModels:           s.llmModels,
      llmIterations:       s.llmIterations,
      llmTopResults:       s.llmTopResults,
      llmLoadingProviders: s.llmLoadingProviders,
      llmLoadingModels:    s.llmLoadingModels,
      activeRunStartTs:    s.activeRunStartTs,
      // Acciones (referencias estables — incluirlas no causa re-renders extra)
      setConfig:        s.setConfig,
      setCombinator:    s.setCombinator,
      setLLMConfig:     s.setLLMConfig,
      startRun:         s.startRun,
      stopRun:          s.stopRun,
      loadRun:          s.loadRun,
      loadHistory:      s.loadHistory,
      deleteRun:        s.deleteRun,
      saveStrategy:     s.saveStrategy,
      downloadYaml:     s.downloadYaml,
      setSort:          s.setSort,
      setExpanded:      s.setExpanded,
      setShowAllResults: s.setShowAllResults,
      showToast:        s.showToast,
      clearResults:     s.clearResults,
      syncProgress:     s.syncProgress,
      startLLMRun:      s.startLLMRun,
      stopLLMRun:       s.stopLLMRun,
      loadLLMHistory:   s.loadLLMHistory,
      loadLLMProviders: s.loadLLMProviders,
      loadLLMModels:    s.loadLLMModels,
      loadLLMIterations: s.loadLLMIterations,
      loadLLMTop:       s.loadLLMTop,
    }))
  )
}

// ── Selectores atómicos (zero re-render penalty) ──────────────────────────────

export const useGeneratorStatus     = () => useGeneratorStore((s) => s.status)
export const useGeneratorRunId      = () => useGeneratorStore((s) => s.runId)
export const useGeneratorRunType    = () => useGeneratorStore((s) => s.runType)
export const useGeneratorProgress   = () => useGeneratorStore((s) => s.progress)
export const useGeneratorLoading    = () => useGeneratorStore((s) => s.loading)
export const useGeneratorToast      = () => useGeneratorStore((s) => s.toast)
export const useGeneratorResults    = () => useGeneratorStore((s) => s.results)
export const useGeneratorAllResults = () => useGeneratorStore((s) => s.allResults)
export const useGeneratorConfig     = () => useGeneratorStore(useShallow((s) => s.config))
export const useGeneratorLLMConfig  = () => useGeneratorStore(useShallow((s) => s.config.llm))
