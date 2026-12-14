/**
 * useCampaignData.ts — three small fetch-on-demand hooks for the campaign
 * governance UI, one per selection level (campaign -> candidate -> artifacts).
 *
 * No polling (unlike `useRobustnessJob`/`useFleetState`): these endpoints are
 * plain synchronous reads of already-persisted evidence, not a long-running
 * job or a live process. Each hook re-fetches whenever its key input(s)
 * change (or on-demand via `refresh`), and is READ-ONLY — none of them ever
 * issue a mutating request (see `campaignApi.ts` module docstring).
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import {
  fetchCampaigns,
  fetchCandidateReport,
  fetchCandidatePerformance,
  fetchStressDetails,
  type StressDetails,
  type CandidatePerformance,
  fetchCandidates,
  fetchRunReport,
  fetchTransitions,
  isApiError,
  type ApiError,
  type Campaign,
  type CandidateStatusReport,
  type Candidate,
  type RunReport,
  type Transition,
} from './campaignApi'

interface FetchState<T> {
  data: T | null
  loading: boolean
  error: ApiError | null
}

function toApiError(exc: unknown): ApiError {
  if (isApiError(exc)) return exc
  return { status: 0, detail: exc instanceof Error ? exc.message : String(exc) }
}

export interface UseCampaignsListResult extends FetchState<Campaign[]> {
  refresh: () => void
}

export function useCampaignsList(): UseCampaignsListResult {
  const [state, setState] = useState<FetchState<Campaign[]>>({
    data: null,
    loading: true,
    error: null,
  })
  const mountedRef = useRef(true)
  // Bumped on every `load()` call (effect re-run or manual `refresh()`) so a
  // response from a SUPERSEDED request can never overwrite state set by a
  // newer one — resolution order of the underlying fetches is not
  // guaranteed. See Judgment Day finding A.
  const requestIdRef = useRef(0)

  const load = useCallback(() => {
    const requestId = ++requestIdRef.current
    setState((prev) => ({ ...prev, loading: true, error: null }))
    fetchCampaigns()
      .then((data) => {
        if (mountedRef.current && requestIdRef.current === requestId) {
          setState({ data, loading: false, error: null })
        }
      })
      .catch((exc) => {
        if (mountedRef.current && requestIdRef.current === requestId) {
          setState({ data: null, loading: false, error: toApiError(exc) })
        }
      })
  }, [])

  useEffect(() => {
    mountedRef.current = true
    void Promise.resolve().then(load)
    return () => {
      mountedRef.current = false
    }
  }, [load])

  return { ...state, refresh: load }
}

export interface UseCampaignCandidatesResult extends FetchState<Candidate[]> {
  refresh: () => void
}

export function useCampaignCandidates(campaignId: string | null): UseCampaignCandidatesResult {
  const [state, setState] = useState<FetchState<Candidate[]>>({
    data: null,
    loading: false,
    error: null,
  })
  const mountedRef = useRef(true)
  // Bumped on every `load()` call so a response belonging to a SUPERSEDED
  // campaign selection can never overwrite the state of a newer selection —
  // see Judgment Day finding A.
  const requestIdRef = useRef(0)

  const load = useCallback(() => {
    const requestId = ++requestIdRef.current
    if (!campaignId) {
      setState({ data: null, loading: false, error: null })
      return
    }
    setState({ data: null, loading: true, error: null })
    fetchCandidates(campaignId)
      .then((data) => {
        if (mountedRef.current && requestIdRef.current === requestId) {
          setState({ data, loading: false, error: null })
        }
      })
      .catch((exc) => {
        if (mountedRef.current && requestIdRef.current === requestId) {
          setState({ data: null, loading: false, error: toApiError(exc) })
        }
      })
  }, [campaignId])

  useEffect(() => {
    mountedRef.current = true
    void Promise.resolve().then(load)
    return () => {
      mountedRef.current = false
    }
  }, [load])

  return { ...state, refresh: load }
}

export interface UseCandidateArtifactsResult {
  report: FetchState<CandidateStatusReport>
  runReport: FetchState<RunReport>
  transitions: FetchState<Transition[]>
  performance: FetchState<CandidatePerformance>
  stress: FetchState<StressDetails>
  refresh: () => void
}

const EMPTY_STATE = { data: null, loading: false, error: null }

/** Fetches the three per-candidate READ endpoints (status report, run
 * report, transition log) independently — each can succeed/fail on its own
 * (e.g. `/report` can 409-refuse via `ReportIntegrityError` while
 * `/run-report` and `/transitions` still succeed), so this never collapses
 * them into a single loading/error flag. */
export function useCandidateArtifacts(
  campaignId: string | null,
  candidateId: string | null,
  options: { performance?: boolean; stress?: boolean } = {},
): UseCandidateArtifactsResult {
  const includePerformance = options.performance === true
  const includeStress = options.stress === true
  const [report, setReport] = useState<FetchState<CandidateStatusReport>>(EMPTY_STATE)
  const [runReport, setRunReport] = useState<FetchState<RunReport>>(EMPTY_STATE)
  const [transitions, setTransitions] = useState<FetchState<Transition[]>>(EMPTY_STATE)
  const [performance, setPerformance] = useState<FetchState<CandidatePerformance>>(EMPTY_STATE)
  const [stress, setStress] = useState<FetchState<StressDetails>>(EMPTY_STATE)
  const mountedRef = useRef(true)
  // Bumped on every `load()` call so a response belonging to a SUPERSEDED
  // candidate selection can never overwrite the state of a newer selection
  // — e.g. candidate A's slow `/report` (409 integrity path) landing after
  // candidate B has already been selected and rendered must NOT attribute
  // A's stage verdicts/integrity badges/run report to B. See Judgment Day
  // finding A.
  const requestIdRef = useRef(0)

  const load = useCallback(() => {
    const requestId = ++requestIdRef.current
    if (!campaignId || !candidateId) {
      setReport(EMPTY_STATE)
      setRunReport(EMPTY_STATE)
      setTransitions(EMPTY_STATE)
      setPerformance(EMPTY_STATE)
      setStress(EMPTY_STATE)
      return
    }
    if (includeStress) {
      setStress({ data: null, loading: true, error: null })
      fetchStressDetails(campaignId, candidateId)
        .then(data => { if (mountedRef.current && requestIdRef.current === requestId) setStress({ data, loading: false, error: null }) })
        .catch(exc => { if (mountedRef.current && requestIdRef.current === requestId) setStress({ data: null, loading: false, error: toApiError(exc) }) })
    } else setStress(EMPTY_STATE)
    setReport({ data: null, loading: true, error: null })
    setRunReport({ data: null, loading: true, error: null })
    setTransitions({ data: null, loading: true, error: null })
    if (includePerformance) {
      setPerformance({ data: null, loading: true, error: null })
      fetchCandidatePerformance(campaignId, candidateId)
        .then(data => { if (mountedRef.current && requestIdRef.current === requestId) setPerformance({ data, loading: false, error: null }) })
        .catch(exc => { if (mountedRef.current && requestIdRef.current === requestId) setPerformance({ data: null, loading: false, error: toApiError(exc) }) })
    } else setPerformance(EMPTY_STATE)

    fetchCandidateReport(campaignId, candidateId)
      .then((data) => {
        if (mountedRef.current && requestIdRef.current === requestId) {
          setReport({ data, loading: false, error: null })
        }
      })
      .catch((exc) => {
        if (mountedRef.current && requestIdRef.current === requestId) {
          setReport({ data: null, loading: false, error: toApiError(exc) })
        }
      })

    fetchRunReport(campaignId, candidateId)
      .then((data) => {
        if (mountedRef.current && requestIdRef.current === requestId) {
          setRunReport({ data, loading: false, error: null })
        }
      })
      .catch((exc) => {
        if (mountedRef.current && requestIdRef.current === requestId) {
          setRunReport({ data: null, loading: false, error: toApiError(exc) })
        }
      })

    fetchTransitions(campaignId, candidateId)
      .then((data) => {
        if (mountedRef.current && requestIdRef.current === requestId) {
          setTransitions({ data, loading: false, error: null })
        }
      })
      .catch((exc) => {
        if (mountedRef.current && requestIdRef.current === requestId) {
          setTransitions({ data: null, loading: false, error: toApiError(exc) })
        }
      })
  }, [campaignId, candidateId, includePerformance, includeStress])

  useEffect(() => {
    mountedRef.current = true
    void Promise.resolve().then(load)
    return () => {
      mountedRef.current = false
    }
  }, [load])

  return { report, runReport, transitions, performance, stress, refresh: load }
}
