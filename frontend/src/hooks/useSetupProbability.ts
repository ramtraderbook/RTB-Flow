/**
 * useSetupProbability — read/fetch hooks for the Setup Probability Engine
 * (SPE) research API (`backend/api/research_routes.py`, prefix
 * `/api/research`). Read-only research surface — SPE never feeds the Signal
 * Engine/bots/AI-to-signals; every hook here is a plain GET (or, for the
 * build job, a fire-and-poll of a backend subprocess job), never a trading
 * action.
 *
 * Endpoint shapes are read directly off `research_routes.py` (source of
 * truth), NOT re-derived from a paraphrase — three cell-bearing endpoints
 * use two different wire shapes for the same conceptual cell:
 *   - Book cells (`/books/{id}`, `/books/latest`): `Cell.to_dict()` ->
 *     `{cell_key, filters, n, outcomes:{p_hat,ci_low,ci_high,method,
 *     n_success}, descriptives, status}`.
 *   - `/cells/{study_id}/{cell_key}` and `/live/scenarios` entries:
 *     `{cell_key, filters, n, p_hat, ci:{low,high,method}, status, ...}`.
 * `normalizeCell()` below unifies both into one shape every component reads,
 * so the UI never special-cases the source endpoint.
 *
 * `useBookBuildJob` clones ONLY the state-machine SHAPE of
 * `components/robustness/useRobustnessJob.ts` (poll-while-running, reattach
 * after F5 via localStorage, cross-job race guards, settled latch, cancel) —
 * the URL paths are adapted to research_routes.py's actual job endpoints
 * (`POST /books/build`, `GET /jobs/{id}`, `POST /jobs/{id}/cancel`, `GET
 * /jobs`), which do NOT match useRobustnessJob's `/run`, `/status/{id}`,
 * `/result/{id}`, `/cancel/{id}` convention — there is no separate `/result`
 * endpoint; the job dict itself carries `book_id` once `status===
 * 'completed'`.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import { API_BASE } from '../config/endpoints'
import { getAppProfile } from '../config/appProfile'

// In the Lab profile the Probability screen belongs to Lab and must never fall
// back to Data: use VITE_LAB_URL, else Lab's default local port.
const LAB_ORIGIN: string = import.meta.env.VITE_LAB_URL || (typeof window !== 'undefined'
  ? `${window.location.protocol}//${window.location.hostname}:8001`
  : 'http://localhost:8001')

export const RESEARCH_BASE = `${getAppProfile() === 'lab' ? LAB_ORIGIN : API_BASE}/api/research`
const LIVE_POLL_MS = 15000
const BUILD_POLL_INTERVAL_MS = 3000
const BUILD_STORAGE_KEY = 'rtb.setupProbability.build.jobId'

// ── Normalized shapes ───────────────────────────────────────────────────

export interface DescriptiveStat {
  mean: number | null
  std: number | null
  p50: number | null
  p90: number | null
}

export interface CellDescriptives {
  mfe_bps: DescriptiveStat | null
  mae_bps: DescriptiveStat | null
  time_to_touch_min: DescriptiveStat | null
}

export type CellStatus = 'OK' | 'INSUFFICIENT_DATA' | 'DEGRADED' | string

export interface NormalizedCell {
  cell_key: string
  filters: Record<string, unknown>
  n: number
  p_hat: number | null
  ci_low: number | null
  ci_high: number | null
  ci_method: string | null
  status: CellStatus
  descriptives?: CellDescriptives | null
  confirmation?: 'confirmed' | 'confirmation-pending' | 'conditional-only' | string | null
  /** spe-dynamic-conditional-probabilities — populated (from `filters`) only
   * when this IS a conditional (dynamic/sequential) cell, i.e. its
   * `cell_key` contains the `f"{context}|{precondition}::{outcome_key}"`
   * literal `|` convention (`stats/conditional.py`). `null` for a base
   * (unconditional) cell — never fabricated. */
  precondition?: string | null
  outcome_key?: string | null
  /** spe-ui-upgrade — raw successes behind `p_hat` (`OutcomeStats.n_success`,
   * `types.py`), e.g. "179 de 538". Populated for the book-cell
   * (`outcomes{...}`) wire shape AND `/cells/{study_id}/{cell_key}`'s flat
   * shape (JD FIX U3 — `research_routes.py` now returns a top-level
   * `n_success`); the `/live/scenarios` (`MatchedScenario.to_dict()`) shape
   * still never carries it, so it stays `null` there (never fabricated). */
  n_success: number | null
}

/** Unifies the book-cell (`outcomes{...}`) and cell-detail/scenario
 * (`p_hat` + `ci{...}`) wire shapes into one `NormalizedCell`. Never
 * fabricates a value: an absent/`null` field stays `null`. */
export function normalizeCell(raw: any): NormalizedCell {
  const outcomes = raw?.outcomes
  const ci = raw?.ci
  return {
    cell_key: raw?.cell_key ?? '',
    filters: raw?.filters ?? {},
    n: raw?.n ?? 0,
    p_hat: outcomes ? outcomes.p_hat ?? null : raw?.p_hat ?? null,
    ci_low: outcomes ? outcomes.ci_low ?? null : ci?.low ?? null,
    ci_high: outcomes ? outcomes.ci_high ?? null : ci?.high ?? null,
    ci_method: outcomes ? outcomes.method ?? null : ci?.method ?? null,
    status: raw?.status ?? 'INSUFFICIENT_DATA',
    descriptives: raw?.descriptives ?? null,
    confirmation: raw?.confirmation ?? null,
    precondition: raw?.filters?.precondition ?? null,
    outcome_key: raw?.filters?.outcome_key ?? null,
    // JD (spe-ui-upgrade) FIX U3 — the /cells/{study_id}/{cell_key} flat
    // shape now carries a top-level `n_success` too (research_routes.py);
    // read it as a fallback so BOTH wire shapes populate this field.
    n_success: outcomes ? (outcomes.n_success ?? null) : (raw?.n_success ?? null),
  }
}

/** JD C1 CRITICAL FIX (spe-dynamic-conditional-probabilities) — the
 * SAME-outcome UNCONDITIONAL counterpart attached to a conditional cell
 * (`stats/conditional.py::aggregate_unconditional_same_outcome`,
 * `live_context._cell_summary()`'s `unconditional` field): same family +
 * SAME outcome_key, ALL qualifying days, no precondition filter — the ONLY
 * honest base for a "dynamic shift" display. `null` when the backend never
 * computed one (never fabricated client-side). */
export interface UnconditionalCounterpart {
  p_hat: number | null
  n: number
  ci_low: number | null
  ci_high: number | null
  ci_method: string | null
  status: CellStatus
}

function normalizeUnconditionalCounterpart(raw: any): UnconditionalCounterpart | null {
  if (raw == null) return null
  const ci = raw?.ci
  return {
    p_hat: raw?.p_hat ?? null,
    n: raw?.n ?? 0,
    ci_low: ci?.low ?? null,
    ci_high: ci?.high ?? null,
    ci_method: ci?.method ?? null,
    status: raw?.status ?? 'INSUFFICIENT_DATA',
  }
}

/** spe-dynamic-conditional-probabilities — a single conditional (dynamic/
 * sequential) cell as emitted by `live_context._cell_summary()`:
 * `{cell_key, precondition, outcome_key, n, p_hat, ci:{low,high,method},
 * status, unconditional, precondition_basis}` (no `filters`/`outcomes`
 * wrapper — a DIFFERENT wire shape than `NormalizedCell`'s sources, so it
 * gets its own normalizer below). */
export interface ConditionalCell {
  cell_key: string
  precondition: string | null
  outcome_key: string | null
  n: number
  p_hat: number | null
  ci_low: number | null
  ci_high: number | null
  ci_method: string | null
  status: CellStatus
  /** JD C1 CRITICAL FIX — the honest same-outcome base for the "dynamic
   * shift" (see `UnconditionalCounterpart`). `null` -> render this cell
   * standalone, NEVER pair it against a different-outcome base scenario. */
  unconditional: UnconditionalCounterpart | null
  /** JD C2 WARNING — discloses when the LIVE precondition detection basis
   * diverges from the mined cell's own window (e.g. `on`'s live detection
   * uses the prior FULL UTC day, a superset of the miner's configurable
   * overnight window). `null` when there is no known divergence (e.g. `va`,
   * detected against the book's own `live_prior_day_vp`). */
  precondition_basis: string | null
}

/** Never fabricates a value: an absent/`null` field stays `null`. */
export function normalizeConditionalCell(raw: any): ConditionalCell {
  const ci = raw?.ci
  return {
    cell_key: raw?.cell_key ?? '',
    precondition: raw?.precondition ?? null,
    outcome_key: raw?.outcome_key ?? null,
    n: raw?.n ?? 0,
    p_hat: raw?.p_hat ?? null,
    ci_low: ci?.low ?? null,
    ci_high: ci?.high ?? null,
    ci_method: ci?.method ?? null,
    status: raw?.status ?? 'INSUFFICIENT_DATA',
    unconditional: normalizeUnconditionalCounterpart(raw?.unconditional),
    precondition_basis: raw?.precondition_basis ?? null,
  }
}

export interface LiveContext {
  symbol: string
  degraded: boolean
  degraded_reason: string | null
  price_basis: string
  price: number | null
  opening_context: string | null
  prior_vah: number | null
  prior_val: number | null
  prior_vpoc: number | null
  volume_z_bucket: string | null
  delta_z_bucket: string | null
  // spe-ui-upgrade — Batch 5 fields (`live_context.py::LiveContext.to_dict()`)
  // that the hook used to silently drop, so they never reached the UI. See
  // that module's "Batch 5 extension" docstring for the honesty disclosure
  // per field (`on_basis`/`ib_basis`/`gap_basis` document WHY a value is
  // `None` or diverges from the offline-mined window).
  on_basis: string | null
  onh: number | null
  onl: number | null
  opening_vs_on: string | null
  ib_basis: string
  ib_high: number | null
  ib_low: number | null
  gap_basis: string
  gap: number | null
  gap_price: number | null
  half_gap_price: number | null
  opening_type: string | null
  // spe-dynamic-conditional-probabilities — TODAY's already-realized
  // ON/VA precondition (see `live_context._resolve_precondition`); `null`
  // when degraded, the reference levels aren't published yet, or NEITHER/
  // BOTH extremes have fired so far (honest XOR-only degrade, never a
  // guess). Study C (`ib`) has no live precondition field — Phase 1 has no
  // live Initial Balance tracker.
  on_precondition: string | null
  va_precondition: string | null
  // spe-ui-explainers (freshness-tolerance fix) — MILD book-vintage
  // staleness (`live_context.py::LIVE_BOOK_MAX_STALE_DAYS`, default 7 days)
  // no longer hard-degrades `degraded` to `true`: the board still classifies
  // normally and returns scenarios, but discloses the anchor's vintage so
  // the UI can render an honest warning instead of silently presenting a
  // 1-2-day-old Value Area as if it were today's true D-1. All `false`/
  // `null` when the book IS exactly today's D-1, or whenever `degraded` is
  // `true` (a hard-degraded context never carries a partial book vintage).
  book_stale: boolean
  book_stale_days: number | null
  book_source_date: string | null
  book_stale_note: string | null
}

export interface LiveScenarioEntry extends NormalizedCell {
  study_id: string
  study_version: string
  data_range: string
  book_id: string
  /** spe-dynamic-conditional-probabilities — this SAME book's dynamic/
   * sequential cell(s) matching TODAY's realized precondition, resolved by
   * the backend and attached to every scenario the book produces. `[]`
   * (never fabricated) when no precondition has fired, the book has no
   * conditional family, or no matching cell exists. When
   * `confirmation === 'conditional-only'`, this entry's own `p_hat`/`ci`/
   * `status` above ARE the conditional cell's own values (Study A/C books
   * have no independent unconditional match) — never a separate "base". */
  conditional: ConditionalCell[]
}

export interface StudyDefinition {
  id: string
  family: string
  version: string
  description: string
  min_n: number
  strata: string[]
  required_features: string[]
  lookback_policy: string
}

export interface BookIndexEntry {
  book_id: string
  study_id: string
  study_version: string
  symbol: string
  built_at: string
  data_range: string
  code_hash: string
  feature_hash: string
  min_n: number
  book_path: string
  created_at: string | null
}

/** `types.py::PriorDayVP` — the book's own recorded finalized D-1 Value
 * Area (JD Round 1 FIX 1), the anchor the live Scenario Board classifies
 * against. `null` for books built before this field existed. */
export interface PriorDayVP {
  vah: number
  val: number
  vpoc: number
  source_date: string
}

export interface ProbabilityBookDetail {
  book_id: string
  study_id: string
  study_version: string
  symbol: string
  built_at: string
  data_range: string
  code_hash: string
  feature_hash: string
  calendar_config: Record<string, unknown>
  min_n: number
  cells: any[]
  global_notes: string[]
  live_prior_day_vp?: PriorDayVP | null
  pagination?: { page: number; page_size: number; total_cells: number }
  disclaimer?: string
}

async function fetchJson<T>(url: string): Promise<{ ok: boolean; status: number; data: T | null; error: string | null }> {
  try {
    const r = await fetch(url)
    if (!r.ok) {
      const detail = await r.json().catch(() => ({}))
      return { ok: false, status: r.status, data: null, error: detail?.detail ? String(detail.detail) : `HTTP ${r.status}` }
    }
    const data = await r.json()
    return { ok: true, status: r.status, data, error: null }
  } catch (e: any) {
    return { ok: false, status: 0, data: null, error: e?.message || 'network error' }
  }
}

// ── Studies ──────────────────────────────────────────────────────────────

export interface UseStudiesResult {
  studies: StudyDefinition[]
  disclaimer: string | null
  loading: boolean
  error: string | null
  refetch: () => void
}

export function useStudies(): UseStudiesResult {
  const [studies, setStudies] = useState<StudyDefinition[]>([])
  const [disclaimer, setDisclaimer] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [tick, setTick] = useState(0)

  useEffect(() => {
    let cancelled = false
    queueMicrotask(() => setLoading(true))
    fetchJson<{ studies: StudyDefinition[]; disclaimer?: string }>(`${RESEARCH_BASE}/studies`).then((res) => {
      if (cancelled) return
      setLoading(false)
      if (res.ok && res.data) {
        setStudies(res.data.studies || [])
        setDisclaimer(res.data.disclaimer || null)
        // JD FIX U4 — clear a stale error from a prior transient failure so
        // a red banner doesn't linger next to fresh data (manual refresh
        // buttons make this especially visible now).
        setError(null)
      } else setError(res.error)
    })
    return () => {
      cancelled = true
    }
  }, [tick])

  return { studies, disclaimer, loading, error, refetch: () => setTick((t) => t + 1) }
}

// ── Live context + scenarios (Scenario Board) ───────────────────────────

export interface UseLiveScenariosResult {
  context: LiveContext | null
  scenarios: LiveScenarioEntry[]
  disclaimer: string | null
  loading: boolean
  isStale: boolean
  error: string | null
  refetch: () => void
}

/** Polls `/live/scenarios` every LIVE_POLL_MS (mirrors `useAccountStatus`'s
 * fetch-immediately + setInterval + mounted-guard pattern). `isStale` tracks
 * fetch-level failures (network/5xx) — the honest per-context staleness
 * (`context.degraded`) is a SEPARATE, backend-computed signal the caller
 * reads off `context` itself, never conflated with this transport-level flag. */
export function useLiveScenarios(): UseLiveScenariosResult {
  const [context, setContext] = useState<LiveContext | null>(null)
  const [scenarios, setScenarios] = useState<LiveScenarioEntry[]>([])
  const [disclaimer, setDisclaimer] = useState<string | null>(null)
  const [loading, setLoading] = useState(true)
  const [isStale, setIsStale] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const mountedRef = useRef(true)
  const [tick, setTick] = useState(0)

  useEffect(() => {
    mountedRef.current = true
    let intervalId: ReturnType<typeof setInterval> | null = null

    const load = async () => {
      const res = await fetchJson<{ context: LiveContext; scenarios: any[]; disclaimer: string }>(
        `${RESEARCH_BASE}/live/scenarios`,
      )
      if (!mountedRef.current) return
      setLoading(false)
      if (res.ok && res.data) {
        setIsStale(false)
        setError(null)
        setContext(res.data.context)
        // Wire shape is `MatchedScenario.to_dict()` (p_hat + ci{low,high,method})
        // plus study_id/study_version/data_range/book_id — normalizeCell()
        // unifies it with the book-cell (`outcomes{...}`) shape so every
        // component reads one flat {p_hat, ci_low, ci_high, ci_method} shape.
        // `conditional` (spe-dynamic-conditional-probabilities) is spread
        // from `raw` LAST so its own array wins over normalizeCell()'s
        // absent default, then immediately overwritten with the NORMALIZED
        // array — `raw.conditional` entries use `_cell_summary()`'s shape
        // (top-level `precondition`/`ci{...}`), never `normalizeCell()`'s.
        setScenarios(
          (res.data.scenarios || []).map(
            (raw) =>
              ({
                ...normalizeCell(raw),
                ...raw,
                conditional: Array.isArray(raw?.conditional)
                  ? raw.conditional.map(normalizeConditionalCell)
                  : [],
              }) as LiveScenarioEntry,
          ),
        )
        setDisclaimer(res.data.disclaimer || null)
      } else {
        setIsStale(true)
        setError(res.error)
      }
    }

    load()
    intervalId = setInterval(load, LIVE_POLL_MS)

    return () => {
      mountedRef.current = false
      if (intervalId) clearInterval(intervalId)
    }

  }, [tick])

  return { context, scenarios, disclaimer, loading, isStale, error, refetch: () => setTick((t) => t + 1) }
}

// ── Book index + detail (Study Explorer) ────────────────────────────────

export interface UseBooksResult {
  books: BookIndexEntry[]
  loading: boolean
  error: string | null
  refetch: () => void
}

export function useBooks(studyId: string | null): UseBooksResult {
  const [books, setBooks] = useState<BookIndexEntry[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [tick, setTick] = useState(0)

  useEffect(() => {
    let cancelled = false
    queueMicrotask(() => setLoading(true))
    const qs = studyId ? `?study_id=${encodeURIComponent(studyId)}` : ''
    fetchJson<{ books: BookIndexEntry[] }>(`${RESEARCH_BASE}/books${qs}`).then((res) => {
      if (cancelled) return
      setLoading(false)
      // JD FIX U4 — clear a stale error on a successful refetch.
      if (res.ok && res.data) {
        setBooks(res.data.books || [])
        setError(null)
      } else setError(res.error)
    })
    return () => {
      cancelled = true
    }
  }, [studyId, tick])

  return { books, loading, error, refetch: () => setTick((t) => t + 1) }
}

export interface UseBookDetailResult {
  book: ProbabilityBookDetail | null
  cells: NormalizedCell[]
  loading: boolean
  error: string | null
  refetch: () => void
}

export function useBookDetail(bookId: string | null, page = 1, pageSize = 50): UseBookDetailResult {
  const [book, setBook] = useState<ProbabilityBookDetail | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [tick, setTick] = useState(0)

  useEffect(() => {
    if (!bookId) {
      queueMicrotask(() => setBook(null))
      return
    }
    let cancelled = false
    queueMicrotask(() => setLoading(true))
    fetchJson<ProbabilityBookDetail>(
      `${RESEARCH_BASE}/books/${encodeURIComponent(bookId)}?page=${page}&page_size=${pageSize}`,
    ).then((res) => {
      if (cancelled) return
      setLoading(false)
      // JD FIX U4 — clear a stale error on a successful refetch.
      if (res.ok && res.data) {
        setBook(res.data)
        setError(null)
      } else setError(res.error)
    })
    return () => {
      cancelled = true
    }
  }, [bookId, page, pageSize, tick])

  const cells = (book?.cells || []).map(normalizeCell)

  return { book, cells, loading, error, refetch: () => setTick((t) => t + 1) }
}

// ── Single-cell full disclosure (CellDetail drilldown) ──────────────────

export interface UseCellDetailResult {
  cell: NormalizedCell | null
  raw: any | null
  loading: boolean
  error: string | null
}

export function useCellDetail(studyId: string | null, cellKey: string | null): UseCellDetailResult {
  const [cell, setCell] = useState<NormalizedCell | null>(null)
  const [raw, setRaw] = useState<any | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!studyId || !cellKey) {
      queueMicrotask(() => {
        setCell(null)
        setRaw(null)
      })
      return
    }
    let cancelled = false
    queueMicrotask(() => {
      setLoading(true)
      setError(null)
    })
    fetchJson<any>(`${RESEARCH_BASE}/cells/${encodeURIComponent(studyId)}/${encodeURIComponent(cellKey)}`).then((res) => {
      if (cancelled) return
      setLoading(false)
      if (res.ok && res.data) {
        setRaw(res.data)
        setCell(normalizeCell(res.data))
      } else {
        setError(res.error)
      }
    })
    return () => {
      cancelled = true
    }
  }, [studyId, cellKey])

  return { cell, raw, loading, error }
}

// ── Build job (POST /books/build, subprocess on .venv-nautilus) ────────

interface StoredJob {
  jobId: string
  startedAt: number
}

function readStored(): StoredJob | null {
  try {
    const raw = localStorage.getItem(BUILD_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw)
    if (parsed && typeof parsed.jobId === 'string') {
      return { jobId: parsed.jobId, startedAt: Number(parsed.startedAt) || Date.now() }
    }
  } catch {
    /* corrupt entry — ignore */
  }
  return null
}

function writeStored(value: StoredJob | null): void {
  try {
    if (value === null) localStorage.removeItem(BUILD_STORAGE_KEY)
    else localStorage.setItem(BUILD_STORAGE_KEY, JSON.stringify(value))
  } catch {
    /* storage unavailable (private mode) — non-fatal */
  }
}

export interface BuildJobBody {
  study_id: string
  date_from: string
  date_to: string
  seed?: number
  symbol?: string
  min_n?: number
  /** spe-ui-upgrade — `research_routes.py::BookBuildBody.source`
   * (`"klines" | "cache" | "klines+flow"`, default `"klines"`). */
  source?: string
}

const TERMINAL_STATUSES = new Set(['completed', 'failed', 'cancelled', 'not_found'])

export interface UseBookBuildJob {
  job: any
  jobs: any[]
  error: string | null
  formError: string | null
  setFormError: (msg: string | null) => void
  expired: boolean
  reattachNotice: string | null
  busy: boolean
  cancelling: boolean
  isRunning: boolean
  startedAt: number | null
  nowTick: number
  launch: (body: BuildJobBody) => Promise<void>
  cancel: () => Promise<void>
  refreshJobs: () => Promise<void>
}

/** Launch + poll state machine for `POST /books/build`. Mirrors
 * `useRobustnessJob`'s safety invariants (settled latch, active-job-id
 * guard against cross-job races, reattach-after-F5) against the DIFFERENT
 * URL shape research_routes.py actually exposes — see module docstring. */
export function useBookBuildJob(): UseBookBuildJob {
  const [job, setJob] = useState<any>(null)
  const [jobs, setJobs] = useState<any[]>([])
  const [error, setError] = useState<string | null>(null)
  const [formError, setFormError] = useState<string | null>(null)
  const [expired, setExpired] = useState(false)
  const [reattachNotice, setReattachNotice] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [cancelling, setCancelling] = useState(false)
  const [startedAt, setStartedAt] = useState<number | null>(null)
  const [nowTick, setNowTick] = useState<number>(Date.now())

  const pollTimer = useRef<any>(null)
  const elapsedTimer = useRef<any>(null)
  const pollInFlight = useRef(false)
  const settled = useRef(false)
  const activeJobIdRef = useRef<string | null>(null)

  const stopPolling = useCallback(() => {
    if (pollTimer.current) {
      clearInterval(pollTimer.current)
      pollTimer.current = null
    }
  }, [])

  const refreshJobs = useCallback(async () => {
    const res = await fetchJson<any[]>(`${RESEARCH_BASE}/jobs`)
    if (res.ok && Array.isArray(res.data)) setJobs(res.data)
  }, [])

  const pollStatus = useCallback(
    async (jobId: string) => {
      if (pollInFlight.current) return
      pollInFlight.current = true
      try {
        const r = await fetch(`${RESEARCH_BASE}/jobs/${encodeURIComponent(jobId)}`)
        if (jobId !== activeJobIdRef.current) return
        if (settled.current) return
        if (r.status === 404) {
          settled.current = true
          stopPolling()
          setExpired(true)
          writeStored(null)
          setJob((prev: any) => (prev ? { ...prev, status: 'not_found' } : prev))
          return
        }
        if (!r.ok) {
          settled.current = true
          stopPolling()
          setJob((prev: any) => (prev ? { ...prev, status: 'failed' } : prev))
          setError(`Estado: HTTP ${r.status} — falló el sondeo; el backend puede no estar disponible.`)
          return
        }
        const j = await r.json()
        if (jobId !== activeJobIdRef.current) return
        if (settled.current) return
        setJob(j)
        if (TERMINAL_STATUSES.has(j.status)) {
          settled.current = true
          stopPolling()
          if (j.status === 'failed') setError(j.error || 'Falló el build de la Probability Book')
          if (j.status === 'cancelled') writeStored(null)
          refreshJobs()
        }
      } catch (e: any) {
        if (jobId !== activeJobIdRef.current) return
        if (settled.current) return
        settled.current = true
        stopPolling()
        setJob((prev: any) => (prev ? { ...prev, status: 'failed' } : prev))
        setError(`Estado: ${e.message} — el backend pudo haberse reiniciado.`)
      } finally {
        pollInFlight.current = false
      }
    },
    [stopPolling, refreshJobs],
  )

  // Poll while queued/running.
  useEffect(() => {
    if (!job?.job_id || (job.status !== 'running' && job.status !== 'queued')) return
    stopPolling()
    pollTimer.current = setInterval(() => pollStatus(job.job_id), BUILD_POLL_INTERVAL_MS)
    return () => stopPolling()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [job?.job_id, job?.status])

  // Live elapsed clock while running.
  useEffect(() => {
    const running = job?.status === 'running' || job?.status === 'queued'
    if (!running || startedAt == null) {
      if (elapsedTimer.current) {
        clearInterval(elapsedTimer.current)
        elapsedTimer.current = null
      }
      return
    }
    setNowTick(Date.now())
    elapsedTimer.current = setInterval(() => setNowTick(Date.now()), 1000)
    return () => {
      if (elapsedTimer.current) {
        clearInterval(elapsedTimer.current)
        elapsedTimer.current = null
      }
    }
  }, [job?.status, startedAt])

  // Reattach on mount + load history.
  useEffect(() => {
    refreshJobs()
    const stored = readStored()
    if (!stored) return
    activeJobIdRef.current = stored.jobId
    let aborted = false
    ;(async () => {
      try {
        const r = await fetch(`${RESEARCH_BASE}/jobs/${encodeURIComponent(stored.jobId)}`)
        if (aborted || stored.jobId !== activeJobIdRef.current) return
        if (r.status === 404) {
          writeStored(null)
          setReattachNotice(
            `Se perdió un job anterior (${stored.jobId}) — el backend se reinició (los jobs viven solo en memoria).`,
          )
          return
        }
        if (!r.ok) return
        const j = await r.json()
        if (aborted || stored.jobId !== activeJobIdRef.current) return
        setStartedAt(stored.startedAt)
        setJob(j)
        setReattachNotice(`Reconectado al job ${stored.jobId} (${j.status}).`)
        if (TERMINAL_STATUSES.has(j.status)) {
          settled.current = true
          if (j.status === 'failed') setError(j.error || 'Falló el build de la Probability Book')
          if (j.status === 'cancelled') writeStored(null)
        }
      } catch {
        /* backend unreachable at mount — keep the stored id for a later retry */
      }
    })()
    return () => {
      aborted = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    return () => {
      stopPolling()
      if (elapsedTimer.current) clearInterval(elapsedTimer.current)
    }
  }, [stopPolling])

  const launch = useCallback(async (body: BuildJobBody) => {
    setError(null)
    setExpired(false)
    setReattachNotice(null)
    settled.current = false
    activeJobIdRef.current = null
    setBusy(true)
    const launchedAt = Date.now()
    try {
      const r = await fetch(`${RESEARCH_BASE}/books/build`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!r.ok) {
        const detail = await r.json().catch(() => ({}))
        const msg = detail?.detail ? String(detail.detail) : `HTTP ${r.status}`
        if (r.status === 400 || r.status === 422) setFormError(msg)
        else setError(msg)
        return
      }
      const j = await r.json()
      if (j.job_id) activeJobIdRef.current = j.job_id
      setStartedAt(launchedAt)
      setJob(j)
      if (j.job_id) writeStored({ jobId: j.job_id, startedAt: launchedAt })
      refreshJobs()
    } catch (e: any) {
      setError(`Lanzamiento: ${e.message}`)
    } finally {
      setBusy(false)
    }
  }, [refreshJobs])

  const cancel = useCallback(async () => {
    const jobId = job?.job_id
    if (!jobId) return
    setCancelling(true)
    try {
      const r = await fetch(`${RESEARCH_BASE}/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' })
      if (!r.ok) {
        const detail = await r.json().catch(() => ({}))
        setError(`Cancelación: ${detail?.detail ? String(detail.detail) : `HTTP ${r.status}`}`)
        return
      }
      const j = await r.json()
      settled.current = true
      stopPolling()
      writeStored(null)
      setJob((prev: any) => ({ ...prev, status: j.job_status || j.status || 'cancelled' }))
      refreshJobs()
    } catch (e: any) {
      setError(`Cancelación: ${e.message}`)
    } finally {
      setCancelling(false)
    }
  }, [job?.job_id, stopPolling, refreshJobs])

  const isRunning = job?.status === 'running' || job?.status === 'queued'

  return {
    job,
    jobs,
    error,
    formError,
    setFormError,
    expired,
    reattachNotice,
    busy,
    cancelling,
    isRunning,
    startedAt,
    nowTick,
    launch,
    cancel,
    refreshJobs,
  }
}
