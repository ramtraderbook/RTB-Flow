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
    expect(screen.getByText('YAML parseado → 2')).toBeInTheDocument()
    await act(async () => { resolveOld({ ok: true, json: async () => report(99) }) })
    expect(screen.queryByText('YAML parseado → 99')).toBeNull()
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(screen.getByText('YAML parseado → 3')).toBeInTheDocument()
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

  it('shows funnel stages in plan order with plan wording', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => report(2) }))
    const { container } = render(<LLMQualityPanel runId="run-1" />)
    await screen.findByText('YAML parseado → 2')
    const lines = Array.from(container.querySelectorAll('[data-stage]')).map(node => node.getAttribute('data-stage'))
    expect(lines).toEqual(['planned', 'parsed', 'schema_ok', 'semantic_ok', 'critic_ok', 'cribado_eligible', 'replay_observed'])
    for (const label of ['Plan creado → 1', 'Schema válido → 1', 'Validador semántico → 1', 'Crítico sin errores → 1', 'Elegible Cribado → 1']) {
      expect(screen.getByText(label)).toBeInTheDocument()
    }
    expect(screen.getByRole('heading', { name: 'Embudo' })).toBeInTheDocument()
  })

  it('keeps the last report and announces it when a later refresh fails', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn().mockResolvedValueOnce({ ok: true, json: async () => report(2) })
      .mockRejectedValueOnce(new Error('network'))
      .mockResolvedValue({ ok: true, json: async () => report(4) })
    vi.stubGlobal('fetch', fetchMock)
    render(<LLMQualityPanel runId="run-1" />)
    await act(async () => {})
    expect(screen.getByText('YAML parseado → 2')).toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(screen.getByText('YAML parseado → 2')).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('No se pudo actualizar; se muestran los datos anteriores.')
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(screen.getByText('YAML parseado → 4')).toBeInTheDocument()
    expect(screen.queryByRole('status')).toBeNull()
  })

  it('renders a partial historical report instead of hiding it', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      funnel: { parsed: 'garbage', semantic_ok: 1 },
      authority: { SCREENING: 2 },
    }) }))
    render(<LLMQualityPanel runId="run-1" />)
    expect(await screen.findByText('Validador semántico → 1')).toBeInTheDocument()
    expect(screen.getByText('YAML parseado → Sin datos')).toBeInTheDocument()
    expect(screen.getByText(/SCREENING: 2/)).toBeInTheDocument()
    expect(screen.getAllByText(/Sin datos/).length).toBeGreaterThan(1)
  })

  it('shows total spend across all attempts, including failed ones', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      ...report(1),
      cost_latency: { ...report(1).cost_latency, all_attempts: { attempts: 5, total_cost_usd: 0.75, cost_usd: { mean: 0.375, p50: 0.25, p90: 0.5 }, latency_ms: { mean: 20, p50: 10, p90: 30 } } },
    }) }))
    render(<LLMQualityPanel runId="run-1" />)
    expect(await screen.findByText('Gasto total (todos los intentos, incluidos fallidos): 0,7500 USD en 5 intentos')).toBeInTheDocument()
  })

  it('renders null or non-object sections as missing data instead of crashing', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      funnel: null, authority: null, rejections: { by_rejection_layer: null }, cost_latency: null, diversity: 'x',
    }) }))
    render(<LLMQualityPanel runId="run-1" />)
    expect(await screen.findByText('YAML parseado → Sin datos')).toBeInTheDocument()
    expect(screen.getByText(/SCREENING: Sin datos/)).toBeInTheDocument()
  })

  it('clears the report when the endpoint later answers 404, but keeps it on server errors', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn().mockResolvedValueOnce({ ok: true, json: async () => report(2) })
      .mockResolvedValueOnce({ ok: false, status: 503 })
      .mockResolvedValue({ ok: false, status: 404 })
    vi.stubGlobal('fetch', fetchMock)
    const { container } = render(<LLMQualityPanel runId="run-1" />)
    await act(async () => {})
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(screen.getByText('YAML parseado → 2')).toBeInTheDocument()
    expect(screen.getByText(/Calidad del generador \(datos desactualizados\)/)).toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(container).toBeEmptyDOMElement()
  })

  it('declares attempts without recorded cost so the total is a minimum', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
      ...report(1),
      cost_latency: { ...report(1).cost_latency, all_attempts: { attempts: 5, cost_unknown_attempts: 3, total_cost_usd: 0.75, cost_usd: { mean: 0.375, p50: 0.25, p90: 0.5 }, latency_ms: { mean: 20, p50: 10, p90: 30 } } },
    }) }))
    render(<LLMQualityPanel runId="run-1" />)
    expect(await screen.findByText(/al menos 0,7500 USD en 5 intentos \(3 sin costo registrado\)/)).toBeInTheDocument()
  })
})
