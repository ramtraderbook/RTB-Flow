/**
 * campaignApi.ts — thin READ-ONLY client for the 5 GET endpoints of
 * `backend_nautilus/api/campaign_routes.py` (Phase 5, `campaign-governance-layer`).
 *
 * Deliberately has NO write/mutate function of any kind — the backend router
 * this talks to is GET-only by design (advancing a candidate, revealing OOS,
 * or minting is out of scope; see that router's module docstring). This
 * client must never grow a POST/PUT/DELETE call.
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
  yaml_path: string
  yaml_sha256: string | null
  owner_approval_ts_ms: number | null
  created_at_ms: number
  updated_at_ms: number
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

export interface StagePanel {
  gate_id: string
  present: boolean
  verdict: string | null
  gate_result_id: number | null
  artifact_path: string | null
  artifact_sha256: string | null
  produced_at_ms: number | null
  linked_to_transition: boolean
  details: Record<string, unknown> | null
  integrity_checked: boolean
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
export interface ResultIndex {
  campaign_id: string
  candidate_id: string
  kind: 'candidate_result' | 'gate_attempt'
  candidate_outcome: string | null
  gate_result_id?: number
  gate_id?: string
  verdict?: string
  currentness?: 'unknown'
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
