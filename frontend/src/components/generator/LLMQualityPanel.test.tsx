import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen, waitFor } from '@testing-library/react'
import LLMQualityPanel from './LLMQualityPanel'

afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals() })

const report = (parsed: number) => ({
  funnel: { planned: 1, parsed, schema_ok: 1, semantic_ok: 1, critic_ok: 1, critic_unavailable: 0, cribado_eligible: 1, replay_observed: 1 },
  rejections: { by_rejection_layer: {} },
  cost_latency: { per_parsed_candidate: { cost_usd: { mean: 1, p50: 1, p90: 1 }, latency_ms: { mean: 5, p50: 5, p90: 5 } } },
  diversity: { distinct_thesis_fingerprints: 1, exact_duplicates: 0 }, authority: { SCREENING: 1, VALIDATED: 1, UNKNOWN: 0 },
})

describe('LLMQualityPanel', () => {
  it('refetches and ignores stale run responses', async () => {
    vi.useFakeTimers()
    let resolveOld!: (value: unknown) => void
    const fetchMock = vi.fn().mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
      .mockResolvedValueOnce({ ok: true, json: async () => report(2) })
      .mockResolvedValue({ ok: true, json: async () => report(3) })
    vi.stubGlobal('fetch', fetchMock)
    const view = render(<LLMQualityPanel runId="old" />)
    view.rerender(<LLMQualityPanel runId="new" />)
    await act(async () => {})
    expect(screen.getByText('Parseo → 2')).toBeInTheDocument()
    await act(async () => { resolveOld({ ok: true, json: async () => report(99) }) })
    expect(screen.queryByText('Parseo → 99')).toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(screen.getByText('Parseo → 3')).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(3)
    view.unmount()
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(fetchMock).toHaveBeenCalledTimes(3)
  })

  it('renders nothing after a 404', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: false, status: 404 })
    vi.stubGlobal('fetch', fetchMock)
    const { container } = render(<LLMQualityPanel runId="run-1" />)
    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    await waitFor(() => expect(container).toBeEmptyDOMElement())
  })

  it('renders the non-financial report and escapes untrusted layer names', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      funnel: { planned: 'not_applicable', parsed: 1234, replay_observed: 2 },
      rejections: { by_rejection_layer: { '<img src=x onerror=alert(1)>': 2 } },
      cost_latency: { per_parsed_candidate: { cost_usd: { mean: 1234.5, p50: null, p90: 2 }, latency_ms: { mean: null, p50: 5, p90: 10 } } },
      diversity: { distinct_thesis_fingerprints: 3, exact_duplicates: 1 },
      authority: { SCREENING: 4, VALIDATED: 2, UNKNOWN: 2, APPROVED: 1, REJECTED: 1, BINDING_UNVERIFIED: 3 },
    }) }))
    const { container } = render(<LLMQualityPanel runId="run-1" />)
    expect(await screen.findByText(/No aplica/)).toBeInTheDocument()
    expect(screen.getAllByText(/—/).length).toBeGreaterThan(0)
    expect(screen.getByText(/1\.234,5000/)).toBeInTheDocument()
    expect(screen.getByText('Replay observado (no es aprobación) → 2')).toBeInTheDocument()
    expect(screen.getByText('Replay ejecutado (VALIDATED): 2')).toBeInTheDocument()
    expect(screen.getByText('Aprobado por filtros con binding verificado: 1')).toBeInTheDocument()
    expect(screen.getByText('Rechazado por filtros: 1')).toBeInTheDocument()
    expect(screen.getByText('Binding no verificado / inválido: 3')).toBeInTheDocument()
    expect(screen.getByText(/SCREENING y Replay ejecutado no implican aprobación/)).toBeInTheDocument()
    expect(screen.getByText(/<img src=x onerror=alert\(1\)>/)).toBeInTheDocument()
    expect(container.querySelector('img')).toBeNull()
    expect(container.querySelector('a')).toHaveAttribute('href', '/api/generator/llm/runs/run-1/quality.md')
  })
})
