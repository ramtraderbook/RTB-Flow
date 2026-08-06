/**
 * Regression tests for Judgment Day finding A: a response belonging to a
 * SUPERSEDED request (older campaign/candidate selection, or an older
 * `refresh()` call) must never overwrite state set by a newer one — even
 * when the older fetch resolves LAST. Each hook is exercised by resolving
 * an older in-flight request AFTER a newer one and asserting the newer
 * selection's data survives untouched.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'
import { useCampaignsList, useCampaignCandidates, useCandidateArtifacts } from './useCampaignData'
import * as campaignApi from './campaignApi'

function deferred<T>() {
  let resolve!: (v: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('useCampaignsList — request supersession', () => {
  it('an older refresh() resolving AFTER a newer one does not overwrite the newer data', async () => {
    const first = deferred<campaignApi.Campaign[]>()
    const second = deferred<campaignApi.Campaign[]>()
    const spy = vi
      .spyOn(campaignApi, 'fetchCampaigns')
      .mockImplementationOnce(() => first.promise)
      .mockImplementationOnce(() => second.promise)

    const { result } = renderHook(() => useCampaignsList())

    act(() => {
      result.current.refresh()
    })

    act(() => {
      second.resolve([{ campaign_id: 'camp-B' } as campaignApi.Campaign])
    })
    await waitFor(() => expect(result.current.data).not.toBeNull())

    act(() => {
      first.resolve([{ campaign_id: 'camp-A' } as campaignApi.Campaign])
    })
    await Promise.resolve()

    expect(result.current.data).toEqual([{ campaign_id: 'camp-B' }])
    spy.mockRestore()
  })
})

describe('useCampaignCandidates — request supersession', () => {
  it("candidate-A response resolving AFTER candidate-B's selection does not overwrite B's data", async () => {
    const first = deferred<campaignApi.Candidate[]>()
    const second = deferred<campaignApi.Candidate[]>()
    const spy = vi.spyOn(campaignApi, 'fetchCandidates').mockImplementation((campaignId: string) => {
      return campaignId === 'camp-A' ? first.promise : second.promise
    })

    const { rerender, result } = renderHook(
      ({ campaignId }: { campaignId: string | null }) => useCampaignCandidates(campaignId),
      { initialProps: { campaignId: 'camp-A' } },
    )

    rerender({ campaignId: 'camp-B' })

    // Resolve the OLDER request (camp-A) AFTER the newer one (camp-B).
    act(() => {
      second.resolve([{ candidate_id: 'cand-B' } as campaignApi.Candidate])
    })
    await waitFor(() => expect(result.current.data).not.toBeNull())

    act(() => {
      first.resolve([{ candidate_id: 'cand-A' } as campaignApi.Candidate])
    })
    await Promise.resolve()

    expect(result.current.data).toEqual([{ candidate_id: 'cand-B' }])
    spy.mockRestore()
  })
})

describe('useCandidateArtifacts — request supersession (evidence attribution)', () => {
  it("candidate A's slow /report resolving AFTER candidate B's selection must not attribute A's evidence to B", async () => {
    const reportA = deferred<campaignApi.CandidateStatusReport>()
    const reportB = deferred<campaignApi.CandidateStatusReport>()
    const reportSpy = vi
      .spyOn(campaignApi, 'fetchCandidateReport')
      .mockImplementation((_campaignId: string, candidateId: string) => {
        return candidateId === 'cand-A' ? reportA.promise : reportB.promise
      })
    // Keep run-report/transitions pending indefinitely — irrelevant to this
    // assertion, but they must not throw (unresolved promises are fine).
    const runReportSpy = vi.spyOn(campaignApi, 'fetchRunReport').mockImplementation(() => new Promise(() => {}))
    const transitionsSpy = vi.spyOn(campaignApi, 'fetchTransitions').mockImplementation(() => new Promise(() => {}))

    const { rerender, result } = renderHook(
      ({ candidateId }: { candidateId: string | null }) => useCandidateArtifacts('camp-1', candidateId),
      { initialProps: { candidateId: 'cand-A' } },
    )

    // Operator clicks candidate B before A's slow /report (e.g. the 409
    // integrity path) has resolved.
    rerender({ candidateId: 'cand-B' })

    act(() => {
      reportB.resolve({
        campaign_id: 'camp-1',
        candidate_id: 'cand-B',
        current_state: 'CRIBADO_PASSED',
        stages: [],
      })
    })
    await waitFor(() => expect(result.current.report.data).not.toBeNull())

    // A's response lands afterwards — must be discarded, not overwrite B.
    act(() => {
      reportA.resolve({
        campaign_id: 'camp-1',
        candidate_id: 'cand-A',
        current_state: 'CANDIDATE_REJECTED',
        stages: [],
      })
    })
    await Promise.resolve()

    expect(result.current.report.data?.candidate_id).toBe('cand-B')
    expect(result.current.report.data?.current_state).toBe('CRIBADO_PASSED')

    reportSpy.mockRestore()
    runReportSpy.mockRestore()
    transitionsSpy.mockRestore()
  })
})
