/**
 * nautilusApi — typed fetch wrappers for /api/nautilus/backtest/*.
 *
 * The interfaces mirror the backend response shapes (backend_nautilus/api/
 * backtest_routes.py + scripts/run_backtest_nautilus.py). Every metric field is
 * optional on purpose: the backend omits whole blocks depending on the run mode
 * (Cribado has no execution_quality, compat has no native slippage, etc.), so a
 * consumer that assumes presence would crash on a valid response.
 */

import type { ExecutionMode, PlannerMode, CacheMode, ResultClass } from './nautilusDoctrine'

const API_BASE = '/api/nautilus/backtest'

export type LimitFillRule = 'cross' | 'touch'

// ── Request shapes ────────────────────────────────────────────────────────────

export interface RunRequest {
  strategy?: string
  yaml_content?: string
  date_from: string
  date_to: string
  capital: number
  leverage: number
  slippage_pct: number
  fees_pct: number
  execution_mode: ExecutionMode
  planner_mode: PlannerMode
  max_ticks?: number | null
  cache_mode: CacheMode | 'legacy'
  cache_dir?: string
  legacy_bar_exits?: boolean
  maker_fees_pct?: number
  limit_fill_rule?: LimitFillRule | null
  latency_ms?: number
  insert_latency_ms?: number
  cancel_latency_ms?: number
  imbalance_warmup_days?: number
  parity_report?: boolean
  l2_manifest_path?: string
  l2_authority_path?: string
  l2_project_id?: string
}

// ── Response shapes ───────────────────────────────────────────────────────────

export type RunLifecycle = 'queued' | 'running' | 'done' | 'error' | 'cancelled'

export interface RunStatus {
  run_id: string
  strategy: string
  date_from: string
  date_to: string
  capital?: number
  leverage?: number
  slippage_pct?: number
  fees_pct?: number
  execution_mode?: string
  planner_mode?: string
  max_ticks?: number | null
  cache_mode?: string
  cache_dir?: string | null
  status: RunLifecycle
  progress_pct?: number
  status_message?: string
  started_at?: number
  finished_at?: number
  elapsed_seconds?: number | null
  error_msg?: string | null
  out_dir?: string | null
  yaml_inline?: boolean
  requested_limit_fill_rule?: LimitFillRule
  log_tail?: string
  result_class?: ResultClass
}

export interface LimitEntryMetrics {
  submitted?: number
  filled?: number
  partially_filled?: number
  cancelled_on_timeout?: number
  post_only_rejected?: number
  invalid_stop_rejected?: number
  invalid_price_rejected?: number
  timeout_overflow_rejected?: number
}

export type MakerLeg = 'entry' | 'tp' | 'sl' | 'other_exit'

export interface MakerFillMetrics {
  maker_fill_count?: number
  taker_fill_count?: number
  maker_fees?: number
  taker_fees?: number
}

export interface LimitExecutionMetrics extends MakerFillMetrics {
  tp_post_only_fallbacks?: number
  by_leg?: Partial<Record<MakerLeg, MakerFillMetrics>>
}

export interface ExecutionQuality {
  trades_total?: number
  trades_with_slippage?: number
  avg_entry_slippage_bps?: number
  avg_exit_slippage_bps?: number
  avg_roundtrip_slippage_bps?: number
  worst_entry_slippage_bps?: number
  worst_exit_slippage_bps?: number
  partial_exit_count?: number
  partial_exit_rate_pct?: number
}

export interface SameBarSlTp {
  ambiguous_bars?: number
  exit_check_bars?: number
  ambiguous_pct?: number
}

export interface LatencyModelMs {
  base?: number
  insert?: number
  cancel?: number
}

export interface ActorPlan {
  runtime_plan?: string
  plan_source?: string
  is_experimental?: boolean
  is_promotable?: boolean | null
  warning?: string
  plan?: { actors?: string[]; [k: string]: unknown }
  advisory_unsupported_count?: number
  advisory_unsupported_indicators?: string[]
  [k: string]: unknown
}

export interface GateMetadata {
  failed_gates?: string[]
  [k: string]: unknown
}

/** Read-only audit from the producer-native L2 replay; omitted facts stay absent. */
export interface L2ExperimentalAudit {
  execution_mode?: 'nautilus_l2_fill'
  result_class?: 'EXPERIMENTAL'
  scope?: 'backtest_only'
  purpose?: 'sensitivity_only'
  promotion_allowed?: false
  evidence_class?: string | null
  fixture_vs_production?: string | null
  execution_mechanics?: string | null
  manifest_identity?: Record<string, unknown> | null
  raw_l2_hashes?: Record<string, unknown> | null
  auxiliary_hashes?: Record<string, unknown> | null
  loaded_strategy_identity?: Record<string, unknown> | null
  loaded_config_identity?: Record<string, unknown> | null
  execution_identity?: Record<string, unknown> | null
  clean_eligible_segments?: Array<Record<string, unknown>> | null
  excluded_segments?: Array<Record<string, unknown>> | null
  gap_clear_reseed?: Record<string, unknown> | null
  genuine_native_fills?: Array<Record<string, unknown>> | null
  fully_contained_trades?: Array<Record<string, unknown>> | null
  censorship?: Record<string, unknown> | null
  gate_evidence?: Record<string, unknown> | null
  fixed_order_macro_decision_audit?: Array<Record<string, unknown>> | null
  bucket_archive_disclaimer?: string | null
  queue_warning?: string | null
  exchange_fifo_claim?: string | null
  segments?: Array<Record<string, unknown>> | null
  streaming?: Record<string, unknown> | null
  [k: string]: unknown
}

export interface Metrics {
  initial_capital?: number
  final_capital?: number
  total_pnl?: number
  total_pnl_pct?: number
  total_trades?: number
  winners?: number
  losers?: number
  win_rate?: number
  gross_profit?: number
  gross_loss?: number
  profit_factor?: number
  avg_win?: number
  avg_loss?: number
  avg_trade?: number
  expectancy?: number
  avg_rr?: number
  max_consecutive_wins?: number
  max_consecutive_losses?: number
  max_drawdown_pct?: number
  max_drawdown_abs?: number
  max_drawdown_abs_peak?: number
  liquidated?: boolean
  sharpe_ratio?: number
  sortino_ratio?: number
  sqn?: number
  calmar_ratio?: number
  total_fees?: number
  max_stagnation_days?: number
  // Trust / fidelity block — dropped by the old UI, surfaced by the new one.
  execution_quality?: ExecutionQuality
  same_bar_sl_tp?: SameBarSlTp
  same_bar_reentries?: number
  latency_model_ms?: LatencyModelMs
  exit_model?: 'native_bracket' | 'bar_close_heuristic' | string
  maker_fees_pct?: number
  days_requested?: number
  days_covered?: number
  days_missing?: string[]
  sortino?: number
  actor_plan?: ActorPlan
  parity_report?: unknown
  parity_warnings?: string[]
  gate_metadata?: GateMetadata
  gate_status?: string
  result_class?: ResultClass
  limit_fill_rule?: LimitFillRule
  limit_entry?: LimitEntryMetrics
  limit_execution?: LimitExecutionMetrics
  l2_experimental_audit?: L2ExperimentalAudit
  validation_status?: string
  execution_mode?: string
  by_exit_reason?: Record<string, Record<string, number>>
  by_market_mode?: Record<string, Record<string, number>>
  [k: string]: unknown
}

export type EquityPoint = number | { timestamp?: number; equity: number; [k: string]: unknown }

export interface RunResult {
  run_id: string
  requested_limit_fill_rule?: LimitFillRule
  strategy?: string
  date_from?: string
  date_to?: string
  execution_mode?: string
  validation_status?: string
  result_class?: ResultClass
  gate_status?: string
  gate_metadata?: GateMetadata
  cache_source?: string | null
  cache_mode?: string
  cache_dir?: string | null
  actor_plan?: ActorPlan
  cache_stats?: Record<string, unknown>
  metrics?: Metrics
  trades?: Array<Record<string, unknown>>
  equity_curve?: EquityPoint[]
  report_text?: string
  [k: string]: unknown
}

export interface DataRange {
  min_date: string | null
  max_date: string | null
  available_days: number
  days: string[]
}

export interface ValidationResult {
  valid: boolean
  errors?: string[]
  warnings?: string[]
  strategy_name?: string | null
}

// ── Error handling ────────────────────────────────────────────────────────────

interface BackendErrorDetail {
  message?: string
  errors?: string[]
  warnings?: string[]
}

/**
 * FastAPI raises HTTPException with `detail` as either a plain string or a
 * structured object. The bulleted-error shape must survive into the thrown
 * Error message, because the RUN failures the trader most needs to read
 * (unsupported indicators, coverage gaps) arrive that way.
 */
async function toError(resp: Response): Promise<Error> {
  let detail: string | BackendErrorDetail | undefined
  try {
    const data = await resp.json()
    detail = data?.detail
  } catch {
    detail = undefined
  }
  if (detail && typeof detail === 'object') {
    const head = detail.message || 'Request failed'
    const bullets = (detail.errors || []).map((e) => `  • ${e}`).join('\n')
    return new Error(bullets ? `${head}\n${bullets}` : head)
  }
  // `detail` is narrowed to string | undefined here (the object case returned
  // above); the cast only satisfies TS's incomplete typeof-object narrowing.
  return new Error((detail as string | undefined) || `${resp.status} ${resp.statusText}`)
}

async function getJson<T>(path: string): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`)
  if (!resp.ok) throw await toError(resp)
  return resp.json() as Promise<T>
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const resp = await fetch(`${API_BASE}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!resp.ok) throw await toError(resp)
  return resp.json() as Promise<T>
}

// ── Public API ────────────────────────────────────────────────────────────────

export async function listStrategies(): Promise<string[]> {
  const data = await getJson<{ strategies?: string[] }>('/strategies')
  return data.strategies || []
}

export function validateYaml(yaml: string): Promise<ValidationResult> {
  return postJson<ValidationResult>('/validate-yaml', { yaml_content: yaml })
}

export function runBacktest(body: RunRequest): Promise<RunStatus> {
  return postJson<RunStatus>('/run', body)
}

export function getStatus(id: string): Promise<RunStatus> {
  return getJson<RunStatus>(`/runs/${id}/status`)
}

export function getResult(id: string): Promise<RunResult> {
  return getJson<RunResult>(`/runs/${id}/result`)
}

export function listRuns(): Promise<RunStatus[]> {
  return getJson<RunStatus[]>('/runs')
}

export async function cancelRun(id: string): Promise<void> {
  const resp = await fetch(`${API_BASE}/runs/${id}`, { method: 'DELETE' })
  if (!resp.ok) throw await toError(resp)
}

export function getDataRange(): Promise<DataRange> {
  return getJson<DataRange>('/data-range')
}
