import { DEFAULT_CONFIG } from '../../../hooks/useGenerator'

type Change = { field: string; initial: unknown; current: unknown }

/** Compare leaf values; arrays are a single user-configurable field. */
export function changesFromDefault(config: any): Change[] {
  const changes: Change[] = []
  const visit = (field: string, initial: any, current: any) => {
    if (initial && current && typeof initial === 'object' && typeof current === 'object' && !Array.isArray(initial) && !Array.isArray(current)) {
      for (const key of new Set([...Object.keys(initial), ...Object.keys(current)])) visit(`${field}.${key}`, initial[key], current[key])
    } else if (JSON.stringify(initial) !== JSON.stringify(current)) changes.push({ field, initial, current })
  }
  for (const key of ['date_from', 'date_to', 'notification_sound_enabled', 'screening_gates', 'llm']) visit(key, (DEFAULT_CONFIG as any)[key], config[key])
  return changes
}

const autoGroups: Record<string, string[]> = {
  universe: ['combinator.modules', 'combinator.num_indicators'],
  market: ['combinator.direction', 'combinator.timeframes', 'combinator.allowed_market_modes'],
  notification: ['notification_sound_enabled'],
  exits: ['combinator.sl_range', 'combinator.sl_step', 'combinator.tp_type', 'combinator.tp1_range', 'combinator.tp2_range', 'combinator.max_hold_range', 'combinator.trailing_enabled', 'combinator.trailing_type'],
  sizing: ['combinator.sizing_mode', 'combinator.base_pct', 'combinator.per_extra_optional', 'combinator.max_pct', 'combinator.fixed_usd_amount'],
  backtest: ['date_from', 'date_to', 'initial_capital', 'leverage', 'slippage_pct'],
  generation: ['combinator.max_strategies'],
  fitness: ['screening_gates', 'min_profit_factor', 'max_drawdown_pct', 'min_trades', 'min_win_rate', 'max_consecutive_losses', 'min_avg_trade_pnl', 'min_avg_trade_pnl_enabled', 'max_stagnation_pct', 'taker_fee', 'maker_fee'],
}

export function autoChangesFromDefault(config: any): Change[] {
  const changes: Change[] = []
  const visit = (field: string, initial: any, current: any) => {
    if (initial && current && typeof initial === 'object' && typeof current === 'object' && !Array.isArray(initial) && !Array.isArray(current)) {
      for (const key of new Set([...Object.keys(initial), ...Object.keys(current)])) visit(`${field}.${key}`, initial[key], current[key])
    } else if (JSON.stringify(initial) !== JSON.stringify(current)) changes.push({ field, initial, current })
  }
  for (const field of Object.values(autoGroups).flat()) {
    const path = field.split('.')
    visit(field, path.reduce((value, key) => value?.[key], DEFAULT_CONFIG as any), path.reduce((value, key) => value?.[key], config))
  }
  return changes
}

export function autoGroupChangeCount(config: any, group: string): number {
  const fields = autoGroups[group] || []
  return autoChangesFromDefault(config).filter(({ field }) => fields.some(prefix => field === prefix || field.startsWith(`${prefix}.`))).length
}

const groups: Record<string, string[]> = {
  model: ['llm.provider', 'llm.model', 'llm.max_budget_usd'],
  memory: ['llm.enabled_archetypes', 'llm.memory_mode', 'llm.memory_top_n'],
  modules: ['llm.indicator_filters.modules'], activity: ['screening_gates'],
  fitness: ['llm.fitness_targets'], exits: ['llm.exit_constraints'],
  capital: ['llm.initial_capital', 'llm.leverage'],
  loop: ['llm.max_iterations', 'llm.target_passed', 'llm.max_consecutive_failures', 'llm.no_improvement_patience', 'llm.temperature', 'llm.temperature_override', 'notification_sound_enabled'],
  composition: ['llm.composition'], experimental: ['llm.features', 'llm.planner_mode', 'llm.critic_llm'],
}

export function groupChangeCount(config: any, group: string): number {
  const fields = groups[group] || []
  return changesFromDefault(config).filter(({ field }) => fields.some(prefix => field === prefix || field.startsWith(`${prefix}.`))).length
}

export function changeCountLabel(count: number): string {
  return `${count} ${count === 1 ? 'cambio' : 'cambios'}`
}

export function formatChangeValue(value: unknown): string {
  if (value == null) return '—'
  if (typeof value === 'boolean') return value ? 'Sí' : 'No'
  if (typeof value === 'number') return new Intl.NumberFormat('es-ES', { maximumFractionDigits: 8 }).format(value)
  if (Array.isArray(value)) return value.length ? value.map(formatChangeValue).join(', ') : '—'
  return String(value)
}
