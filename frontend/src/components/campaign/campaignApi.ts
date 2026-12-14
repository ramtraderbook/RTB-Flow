/**
 * Campaign read and protected mutation client.
 *
 * Response shapes are copied VERBATIM from `campaign_routes.py`'s
 * `_row_to_*_dict` helpers and `campaign/reporting.py`'s `StagePanel`/
 * `CandidateStatusReport`/`RunReport` dataclasses — read those files before
 * changing a field name here, never guess.
 *
 * Error handling: the backend maps `CampaignNotFound`/`CandidateNotFound` to
 * 404, `ReportIntegrityError` (a persisted-evidence self-contradiction, the
 * report REFUSING to render) to 409, and a not-yet-initialized schema to 503
 * — all three are real, distinct states the UI must show, never a generic
 * "something went wrong" toast. `HTTPException.detail` on this router is
 * always a plain string (no FastAPI 422 array shape — there is no request
 * body to validate on a GET), so no array-normalization is needed here.
 */
import { LAB_API_BASE as API_BASE } from '../../config/endpoints'

export interface ApiError {
  status: number
  detail: string
}

export function isApiError(value: unknown): value is ApiError {
  return (
    typeof value === 'object' &&
    value !== null &&
    typeof (value as ApiError).status === 'number' &&
    typeof (value as ApiError).detail === 'string'
  )
}

async function getJson<T>(url: string): Promise<T> {
  let response: Response
  try {
    response = await fetch(url)
  } catch (exc: any) {
    const err: ApiError = { status: 0, detail: exc?.message || 'network error' }
    throw err
  }
  if (!response.ok) {
    const body = await response.json().catch(() => ({}) as Record<string, unknown>)
    const detail = typeof body?.detail === 'string' ? body.detail : `HTTP ${response.status}`
    const err: ApiError = { status: response.status, detail }
    throw err
  }
  return response.json() as Promise<T>
}

// ── Shapes (verbatim from the backend — see module docstring) ──────────────

export interface Campaign {
  campaign_id: string
  created_at_ms: number
  symbol: string
  is_from: string
  is_to: string
  status: string
}

export interface Candidate {
  candidate_id: string
  campaign_id: string
  state: string
  yaml_path: string | null
  yaml_sha256: string | null
  owner_approval_ts_ms: number | null
  inferred_parameters_approved?: boolean
  created_at_ms: number | null
  updated_at_ms: number | null
}

export interface Transition {
  id: number
  from_state: string
  to_state: string
  ts_ms: number
  actor: string
  reason: string | null
  gate_result_id: number | null
}

export interface OatPoint {
  point_id?: string; parameter?: string; value?: number | string; offset?: number
  trades?: number; pnl?: number; robust?: boolean; status?: string
}
export interface OatSummary {
  verdict?: string; threshold?: number; robust_fraction?: number
  criterion?: string; profitable_fraction?: number; median_pnl?: number; p25_pnl?: number
  min_profitable_fraction?: number; min_median_retention?: number
  n_neighbours?: number; n_robust?: number; n_invalid?: number; points: OatPoint[]
}

export interface CompanionArtifact { available: boolean; sha256: string | null }
export type StageDetails = Record<string, unknown> & {
  companion_artifacts?: Partial<Record<'equity' | 'trades', CompanionArtifact>>
}

export interface StagePanel {
  gate_id: string
  present: boolean
  verdict: string | null
  gate_result_id: number | null
  artifact_path: null
  artifact_sha256: string | null
  produced_at_ms: number | null
  linked_to_transition: boolean
  details: StageDetails | null
  integrity_checked: boolean
  mc_stress?: Record<string, number> | null
}

export interface CandidateStatusReport {
  campaign_id: string
  candidate_id: string
  current_state: string
  stages: StagePanel[]
}

export interface RunReport {
  campaign_id: string
  candidate_id: string
  is_from: string
  is_to: string
  /** ONLY the state of the reserved OOS window — never `oos_from`/`oos_to`.
   * See the hard UI rule in the module docstring of `RunReportPanel.tsx`. */
  oos_status: 'reserved' | 'revealed' | 'consumed' | string
  in_sample_metrics: Record<string, unknown> | null
  /** ALWAYS the literal string `"not_modeled"` — never a number. See
   * `RunReportPanel.tsx`. */
  unsatisfiable_risk_skips: string
  inferred_parameters_json: string | null
  inferred_parameters_approved: boolean
  owner_approval_ts_ms: number | null
  minted_yaml_sha256: string | null
}

// T7 indexes are state/request metadata, not validated financial evidence.
export interface ConfigurationLink {
  config_id: string
  strategy_id: string
  yaml_sha256: string
  symbol: string
  primary_timeframe: string
  entry_cadence: '5m'
  link_status: 'REQUESTED_UNVERIFIED' | 'YAML_HASH_MATCH'
}
export interface ExecutionIndex {
  campaign_id: string
  candidate_id: string
  state: string
  latest_gate: { gate_result_id: number; gate_id: string; verdict: string } | null
  configurations: ConfigurationLink[]
  integrity_checked: false
}
export interface ResultSummary {
  replay_verdict: string | null; total_trades: number | null; total_pnl: number | null; total_pnl_haircut: number | null
  total_pnl_pct: number | null; profit_factor: number | null; win_rate: number | null; max_drawdown_pct: number | null
  sharpe_ratio: number | null; window_from: string | null; window_to: string | null; stages: Record<string, string>
}
export interface ResultIndex {
  campaign_id: string
  candidate_id: string
  kind: 'candidate_result' | 'gate_attempt'
  candidate_outcome: string | null
  gate_result_id?: number
  gate_id?: string
  verdict?: string
  currentness?: 'unknown'
  summary?: ResultSummary | null
  summary_error?: 'integrity'
  configurations: ConfigurationLink[]
  integrity_checked: false
}
export interface LibraryStrategy {
  strategy_id: string
  versions: {
    yaml_sha256: string
    configurations: {
      config_id: string; symbol: string; primary_timeframe: string; entry_cadence: '5m'
      links: { campaign_id: string; candidate_id: string; status: ConfigurationLink['link_status'] }[]
    }[]
  }[]
}
export interface IndexPage<T> {
  items: T[]; page: number; page_size: number; total: number; total_pages: number
}
export interface IndexQuery {
  page: number; page_size: number; q: string; state: string; sort: 'newest' | 'oldest'
}
export function fetchIndexPage(view: 'executions' | 'results', query: IndexQuery) {
  const params = new URLSearchParams({ page: String(query.page), page_size: String(query.page_size),
    q: query.q, sort: query.sort })
  if (query.state) params.set('state', query.state)
  return getJson<IndexPage<ExecutionIndex | ResultIndex>>(`${API_BASE}/api/campaigns/${view}/page?${params}`)
}
export const fetchExecutionIndex = () => getJson<ExecutionIndex[]>(`${API_BASE}/api/campaigns/executions`)
export const fetchResultIndex = () => getJson<ResultIndex[]>(`${API_BASE}/api/campaigns/results`)
export const fetchLibraryIndex = () => getJson<LibraryStrategy[]>(`${API_BASE}/api/campaigns/library`)
export const libraryYamlUrl = (strategyId: string, hash: string) =>
  `${API_BASE}/api/campaigns/library/${encodeURIComponent(strategyId)}/versions/${encodeURIComponent(hash)}/yaml`

// ── Endpoints ────────────────────────────────────────────────────────────

export interface CampaignJobResult { status?: string; config_id?: string; next_action?: 'rerun_with_config' | 'ingest_evidence' | 'review_evidence'; kind?: string; state?: string; verdict?: string; steps?: number; count?: number; downstream_calls?: number }
export interface CampaignJob { job_id: string; campaign_id: string; candidate_id: string; status: string; exit_code: number | null; result: CampaignJobResult | null; started_at: string | null; ended_at: string | null }
export interface StageRun { run_id: string; candidate_id: string; stage: string; status: string; attempt: number; heartbeat_at_ms: number | null; deadline_at_ms: number | null }
export interface FunnelData { funnel: { status: string; shortlist_k: number; winner_candidate_id: string | null } | null; members: { position: number; candidate_id: string; activity_trades: number | null }[]; attempts: { position: number; candidate_id: string; verdict: string }[]; discards: unknown[] }
export interface Preflight { ok: boolean; items: { id: string; severity: string; status: string; detail: string }[] }
const campaignPath = (id: string) => `${API_BASE}/api/campaigns/${encodeURIComponent(id)}`
const candidatePath = (id: string, candidate: string) => `${campaignPath(id)}/candidates/${encodeURIComponent(candidate)}`
async function postJson<T>(url: string, body: unknown, token: string, evidence = false): Promise<T> {
  let response: Response
  try { response = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json', 'X-RTB-Campaign-Action': '1', ...(token ? { 'X-RTB-Live-Token': token } : {}) }, body: JSON.stringify(body) }) }
  catch (error: any) { throw { status: 0, detail: error?.message ?? 'network error' } as ApiError }
  if (!response.ok) {
    const data = await response.json().catch(() => ({}))
    let detail = typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail ?? `HTTP ${response.status}`)
    if (evidence && response.status === 409 && detail === 'unsigned') {
      const labels: Record<string, string> = {
        key_unavailable: 'Clave de firma no disponible', signing_failed: 'Falló la firma',
        signing_disabled: 'Firma deshabilitada', signature_missing: 'Falta la firma',
      }
      const cause = response.headers?.get('X-RTB-Evidence-Signing-Cause')
      if (cause && Object.hasOwn(labels, cause)) detail += ` — ${labels[cause]}`
    }
    throw { status: response.status, detail } as ApiError
  }
  return response.json() as Promise<T>
}
export const createCampaign = (body: { config_id: string; campaign_id: string; candidate_id: string }, token: string) => postJson<unknown>(`${API_BASE}/api/campaigns/actions/create`, body, token)
export const addVariant = (id: string, body: { config_id: string; candidate_id: string }, token: string) => postJson<unknown>(`${campaignPath(id)}/variants`, body, token)
export const approveParameters = (id: string, candidate: string, body: { config_id: string; params: Record<string, unknown>; expected_yaml_sha256: string }, token: string) => postJson<unknown>(`${candidatePath(id, candidate)}/approve-parameters`, body, token)
export const campaignPreflight = (id: string, candidate: string, body: { stage?: string }, token: string) => postJson<Preflight>(`${candidatePath(id, candidate)}/preflight`, body, token)
export interface EvidenceRecord { evidence_id: string | null; kind: 'paper' | 'testnet' | null; session_id: string | null; ingested_at_ms: number | null; snapshot_sha256: string | null; superseded_by?: string | null; superseded?: boolean }
export const ingestEvidence = (id: string, candidate: string, body: { kind: 'paper' | 'testnet'; session_dir: string; replay_dir?: string; supersede?: string; supersede_reason?: string }, token: string) => postJson<EvidenceRecord>(`${candidatePath(id, candidate)}/evidence`, body, token, true)
export const listEvidence = (id: string, candidate: string) => getJson<EvidenceRecord[]>(`${candidatePath(id, candidate)}/evidence`)
export const runCampaign = (id: string, candidate: string, body: { max_steps: number; run_timeout_s: number; cleanup_timeout_s: number; staging_root: string; examples: string; smoke_from: string; smoke_to: string; actor: string; latency_results_root?: string; scenarios_results_root?: string; wfo_max_fold_profit_share?: number; dsr_min?: number; sensitivity_n_trials?: number; testnet_min_sessions?: number; testnet_max_age_days?: number; allow_real_approval_evidence?: boolean }, token: string) => postJson<{ job_id: string }>(`${candidatePath(id, candidate)}/run`, body, token)
export const openFunnel = (id: string, k: number, token: string) => postJson<unknown>(`${campaignPath(id)}/funnel/open`, { k }, token)
export const freezeFunnel = (id: string, token: string) => postJson<unknown>(`${campaignPath(id)}/funnel/freeze`, {}, token)
export const discardCandidate = (id: string, candidate_id: string, reason: string, token: string) => postJson<unknown>(`${campaignPath(id)}/funnel/discard`, { candidate_id, reason }, token)
export const fetchCampaignJob = (id: string) => getJson<CampaignJob>(`${API_BASE}/api/campaigns/jobs/${encodeURIComponent(id)}`)
export const fetchCampaignJobs = (id: string) => getJson<CampaignJob[]>(`${API_BASE}/api/campaigns/jobs?campaign_id=${encodeURIComponent(id)}`)
export const fetchFunnel = (id: string) => getJson<FunnelData>(`${campaignPath(id)}/funnel`)
export const fetchStageRuns = (id: string) => getJson<StageRun[]>(`${campaignPath(id)}/stage-runs`)

export function fetchCampaigns(): Promise<Campaign[]> {
  return getJson<Campaign[]>(`${API_BASE}/api/campaigns`)
}

export function fetchCandidates(campaignId: string): Promise<Candidate[]> {
  return getJson<Candidate[]>(
    `${API_BASE}/api/campaigns/${encodeURIComponent(campaignId)}/candidates`,
  )
}

export function fetchTransitions(campaignId: string, candidateId: string): Promise<Transition[]> {
  return getJson<Transition[]>(
    `${API_BASE}/api/campaigns/${encodeURIComponent(campaignId)}/candidates/${encodeURIComponent(candidateId)}/transitions`,
  )
}

export type Metrics = Record<string, number>
export interface CandidatePerformance {
  campaign_id: string; candidate_id: string
  replay: null | { gate_result_id: number; verdict: string; window: { from: string; to: string }; execution: Record<string, string | number | boolean | { prob_fill_on_limit?: number; prob_slippage?: number; seed?: number } | null>; metrics: Metrics; breakdowns: Record<string, Record<string, unknown>>; equity: { status: 'snapshot_verified' | 'digest_verified' | 'source_bound' | 'unavailable'; points: { t: number; equity: number }[]; initial_capital: number | null }; trades: { status: 'snapshot_verified' | 'digest_verified' | 'source_bound' | 'unavailable'; total: number; rows: { entry_time_ms: number | null; exit_time_ms: number | null; side: string | null; entry_price: number | null; exit_price: number | null; quantity: number | null; pnl_net: number | null; pnl_pct: number | null; exit_reason: string | null; duration_s: number | null; market_mode: string | null }[] } }
  oos: null | { gate_result_id: number; verdict: string; status: string; metrics: Metrics }
  wfo: null | { gate_result_id: number; verdict: string; summary: Record<string, number | string>; folds: { fold_id: string | number; decay_pct: number | null; decay_scoreable?: boolean; is_metrics: Metrics; oos_metrics: Metrics }[] }
}
export interface StressDetails {
  scenarios: null | { gate_verdict: string; receipt_verdict: string; accept_caution_opt_in: boolean; rows: { name: string; baseline_pnl: number; stressed_pnl: number; retention_ratio: number; passed: boolean }[] }
  latency: null | { gate_verdict: string; exit_model: string; judged_tier_ms: number | null; receipt_passed: boolean | null; cells: { latency_ms: number; total_pnl: number; total_trades: number; win_rate: number; max_drawdown_pct: number }[] }
}
export const fetchStressDetails = (campaignId: string, candidateId: string) =>
  getJson<StressDetails>(`${candidatePath(campaignId, candidateId)}/stress-details`)

export const fetchCandidatePerformance = (campaignId: string, candidateId: string) =>
  getJson<CandidatePerformance>(`${candidatePath(campaignId, candidateId)}/performance`)

export function fetchCandidateReport(
  campaignId: string,
  candidateId: string,
): Promise<CandidateStatusReport> {
  return getJson<CandidateStatusReport>(
    `${API_BASE}/api/campaigns/${encodeURIComponent(campaignId)}/candidates/${encodeURIComponent(candidateId)}/report`,
  )
}

export function fetchRunReport(campaignId: string, candidateId: string): Promise<RunReport> {
  return getJson<RunReport>(
    `${API_BASE}/api/campaigns/${encodeURIComponent(campaignId)}/candidates/${encodeURIComponent(candidateId)}/run-report`,
  )
}
