import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import LLMQualityPanel, { QualityPanelGate } from './LLMQualityPanel'
import { clearCapabilitiesCache, fetchCapabilities } from '../../utils/runCapabilities'

afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); clearCapabilitiesCache() })

const report = (parsed: number) => ({
  funnel: { planned: 1, parsed, schema_ok: 1, semantic_ok: 1, critic_ok: 1, critic_unavailable: 0, cribado_eligible: 1, replay_observed: 1 },
  rejections: { by_rejection_layer: {} },
  cost_latency: { per_parsed_candidate: { cost_usd: { mean: 1, p50: 1, p90: 1 }, latency_ms: { mean: 5, p50: 5, p90: 5 } } },
  diversity: { distinct_thesis_fingerprints: 1, exact_duplicates: 0 }, authority: { SCREENING: 1, VALIDATED: 1, UNKNOWN: 0 },
})

describe('LLMQualityPanel', () => {
  it('shows proposal mechanism diversity without financial claims', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ ...report(1), mechanism_diversity: { distinct_mechanisms: 2, distinct_indicators: 3, normalized_entropy: 0.5, dominant_mechanism: { direction: 'LONG', families: ['orderflow_momentum'] }, dominant_share: 0.75 } }) }))
    render(<LLMQualityPanel runId="r" board />)
    expect(await screen.findByText('Mecanismos distintos: 2')).toBeInTheDocument()
    expect(screen.getByText('Indicadores distintos: 3')).toBeInTheDocument()
    expect(screen.getByText('Entropía de mecanismos: 0,50')).toBeInTheDocument()
    expect(screen.getByText(/Mecanismo dominante: LONG/)).toHaveTextContent('75,0 %')
    expect(screen.queryByText('Diversidad de propuestas, no evidencia financiera.')).not.toBeInTheDocument()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Diversidad de mecanismos' }))
    expect(screen.getByText(/Diversidad de propuestas, no evidencia financiera/)).toBeInTheDocument()
    expect(screen.getByRole('tooltip')).toHaveTextContent('Diversidad de propuestas, no evidencia financiera.')
  })
  it('expone las aclaraciones de calidad y datos ausentes', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => report(1) }))
    render(<LLMQualityPanel runId="r" board />)
    await screen.findByText('YAML parseado → 1')
    for (const [label, full] of [
      ['Ayuda: Calidad del generador', 'Evidencia descriptiva, no aprobación financiera. VALIDATED significa Replay Nautilus ejecutado, no rentabilidad.'],
      ['Ayuda: Distribución por iteración', 'p95 y distribución por iteración: Sin datos · requiere backend'],
    ]) {
      expect(screen.queryByText(full)).not.toBeInTheDocument()
      const button = screen.getByRole('button', { name: label })
      fireEvent.focus(button)
      expect(screen.getByRole('tooltip')).toHaveTextContent(full)
      fireEvent.blur(button)
    }
  })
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
    const { container } = render(<LLMQualityPanel runId="run-1" board />)
    expect(await screen.findByText(/No aplica/)).toBeInTheDocument()
    expect(screen.getAllByText(/—/).length).toBeGreaterThan(0)
    expect(screen.getByText(/1\.234,5000/)).toBeInTheDocument()
    expect(screen.getByText('Replay observado (no es aprobación) → 2')).toBeInTheDocument()
    expect(screen.getByText('Replay ejecutado (VALIDATED): 2')).toBeInTheDocument()
    expect(screen.getByText('Aprobado por filtros con binding verificado: 1')).toBeInTheDocument()
    expect(screen.getByText('Rechazado por filtros: 1')).toBeInTheDocument()
    expect(screen.getByText('Binding no verificado / inválido: 3')).toBeInTheDocument()
    expect(screen.queryByText(/SCREENING y Replay ejecutado no implican aprobación/)).not.toBeInTheDocument()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Autoridad' }))
    expect(screen.getByText(/SCREENING y Replay ejecutado no implican aprobación/)).toBeInTheDocument()
    expect(screen.getByRole('tooltip')).toHaveTextContent('SCREENING y Replay ejecutado no implican aprobación ni rentabilidad. Los rechazos requieren binding verificado; los bindings no verificados corresponden a Replay ejecutados.')
    fireEvent.blur(screen.getByRole('button', { name: 'Ayuda: Autoridad' }))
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

  // Text queries can see content inside a closed <details>; open it before interacting.
  const openCompare = async (parsed: number) => {
    await screen.findByText(`YAML parseado → ${parsed}`)
    fireEvent.click(screen.getByText('Calidad del generador'))
    return screen.findByRole('textbox', { name: 'Run a comparar' })
  }

  it('styles the standalone comparison input while preserving editing', async () => {
    const { CompareRuns } = await import('./LLMQualityPanel')
    render(<CompareRuns runId="run-1" url="/quality" />)
    const input = screen.getByRole('textbox', { name: 'Run a comparar' })
    expect(input).toHaveClass('neural-compare-input')
    fireEvent.change(input, { target: { value: 'run-2' } })
    expect(input).toHaveValue('run-2')
  })

  it('compares with another run and shows the corpus verdict and generation differences', async () => {
    const comparison = {
      schema_version: 1,
      a: { run_id: 'run-1', report: report(2) }, b: { run_id: 'run-2', report: report(5) },
      corpus: { comparable: true, differences: [], missing: [], fields: {} },
      generation: { differences: ['model'], fields: { model: { a: 'gpt-6.1-terra', b: 'gpt-6-luna', equal: false } }, prompt_template_version: 'unknown' },
    }
    const fetchMock = vi.fn((url: string) => Promise.resolve(url.includes('/compare/')
      ? { ok: true, status: 200, json: async () => comparison }
      : { ok: true, status: 200, json: async () => report(2) }))
    vi.stubGlobal('fetch', fetchMock)
    render(<LLMQualityPanel runId="run-1" />)
    const input = await openCompare(2)
    fireEvent.change(input, { target: { value: ' run 2/x ' } })
    const compareButton = screen.getByRole('button', { name: 'Comparar' })
    expect(compareButton).toHaveClass('neural-compare-button')
    fireEvent.click(compareButton)
    expect(await screen.findByText('Mismo corpus: comparable')).toBeInTheDocument()
    const full = 'Comparación descriptiva, no financiera: no ordena ni aprueba estrategias.'
    expect(screen.queryByText(full)).not.toBeInTheDocument()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Comparación descriptiva' }))
    expect(screen.getByRole('tooltip')).toHaveTextContent(full)
    fireEvent.blur(screen.getByRole('button', { name: 'Ayuda: Comparación descriptiva' }))
    expect(screen.getByText('Comparado con: run-2')).toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledWith('/api/generator/llm/runs/run-1/quality/compare/run%202%2Fx')
    expect(screen.getByText('model: gpt-6.1-terra → gpt-6-luna')).toBeInTheDocument()
    expect(screen.getByText('YAML parseado: 2 → 5')).toBeInTheDocument()
    expect(screen.getByText(/Versión de plantilla de prompt: desconocida/)).toBeInTheDocument()
  })

  it('shows persisted prompt identity in a comparison', async () => {
    const comparison = { a: { report: report(1) }, b: { report: report(1) }, corpus: { comparable: true }, generation: { system_prompt_identity: { a: 'v1', b: 'v2', equal: false } } }
    vi.stubGlobal('fetch', vi.fn((url: string) => Promise.resolve({ ok: true, json: async () => url.includes('/compare/') ? comparison : report(1) })))
    render(<LLMQualityPanel runId="run-1" />)
    const input = await openCompare(1)
    fireEvent.change(input, { target: { value: 'run-2' } })
    fireEvent.click(screen.getByRole('button', { name: 'Comparar' }))
    expect(await screen.findByText('Versión de plantilla de prompt: v1 → v2')).toBeInTheDocument()
  })

  it('explains when the other run cannot be compared', async () => {
    const fetchMock = vi.fn((url: string) => Promise.resolve(url.includes('/compare/')
      ? { ok: false, status: 404, json: async () => ({ detail: 'Not Found' }) }
      : { ok: true, status: 200, json: async () => report(2) }))
    vi.stubGlobal('fetch', fetchMock)
    render(<LLMQualityPanel runId="run-1" />)
    const input = await openCompare(2)
    fireEvent.change(input, { target: { value: 'run-9' } })
    fireEvent.click(screen.getByRole('button', { name: 'Comparar' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('No se puede comparar: el otro run no existe o no tiene el reporte de calidad activado.')
    expect(screen.getByText('YAML parseado → 2')).toBeInTheDocument()
  })

  it('maps compare failures to their real cause', async () => {
    const statuses: Array<number | 'network'> = [422, 500, 'network']
    const fetchMock = vi.fn((url: string) => {
      if (!url.includes('/compare/')) return Promise.resolve({ ok: true, status: 200, json: async () => report(2) })
      const next = statuses.shift()
      return next === 'network' ? Promise.reject(new Error('offline')) : Promise.resolve({ ok: false, status: next, json: async () => ({}) })
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<LLMQualityPanel runId="run-1" />)
    const input = await openCompare(2)
    fireEvent.change(input, { target: { value: 'run-1' } })
    fireEvent.click(screen.getByRole('button', { name: 'Comparar' }))
    // Generous timeouts: the full suite runs under heavy parallel load.
    expect(await screen.findByRole('alert', {}, { timeout: 5000 })).toHaveTextContent('Elegí un run distinto del actual.')
    fireEvent.submit(screen.getByRole('button', { name: 'Comparar' }).closest('form')!)
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('No se pudo comparar (error del servidor o de red). Reintentá.'), { timeout: 5000 })
  }, 20000)

  it('shows only the latest comparison and hides the funnel across different corpora', async () => {
    let resolveSlow!: (value: unknown) => void
    const comparisonFor = (runId: string) => ({
      a: { run_id: 'run-1', report: report(2) }, b: { run_id: runId, report: report(7) },
      corpus: { comparable: false, differences: ['strategy_brief'], missing: [] },
      generation: { differences: [], fields: {}, prompt_template_version: 'unknown' },
    })
    const fetchMock = vi.fn((url: string) => {
      if (url.endsWith('/compare/slow')) return new Promise(resolve => { resolveSlow = resolve })
      if (url.endsWith('/compare/fast')) return Promise.resolve({ ok: true, status: 200, json: async () => comparisonFor('fast') })
      return Promise.resolve({ ok: true, status: 200, json: async () => report(2) })
    })
    vi.stubGlobal('fetch', fetchMock)
    render(<LLMQualityPanel runId="run-1" />)
    const input = await openCompare(2)
    fireEvent.change(input, { target: { value: 'slow' } })
    fireEvent.click(screen.getByRole('button', { name: 'Comparar' }))
    fireEvent.change(input, { target: { value: 'fast' } })
    fireEvent.click(screen.getByRole('button', { name: 'Comparar' }))
    expect(await screen.findByText('Comparado con: fast')).toBeInTheDocument()
    await act(async () => { resolveSlow({ ok: true, status: 200, json: async () => comparisonFor('slow') }) })
    expect(screen.queryByText('Comparado con: slow')).toBeNull()
    expect(screen.getByText('Corpus distinto: no comparable (difiere: strategy_brief)')).toBeInTheDocument()
    expect(screen.getByText('El embudo no se compara entre corpus distintos o desconocidos.')).toBeInTheDocument()
    expect(screen.queryByText('YAML parseado: 2 → 7')).toBeNull()
  })

  it('stops polling once the report is definitively unavailable (404)', async () => {
    vi.useFakeTimers()
    const fetchMock = vi.fn().mockResolvedValue({ ok: false, status: 404 })
    vi.stubGlobal('fetch', fetchMock)
    render(<LLMQualityPanel runId="run-off" />)
    await act(async () => {})
    await act(async () => { await vi.advanceTimersByTimeAsync(30000) })
    expect(fetchMock).toHaveBeenCalledTimes(1)
  })

  it.each([
    [{ ok: true, status: 200, json: async () => ({ milestone: false, quality_dashboard: false }) }, false],
    [{ ok: true, status: 200, json: async () => ({ milestone: false, quality_dashboard: true }) }, true],
    [{ ok: false, status: 404, json: async () => ({}) }, true],
  ])('only requests the report when the run has the dashboard (%#)', async (caps, requested) => {
    const fetchMock = vi.fn(async (url: string) => (url.endsWith('/capabilities') ? caps : { ok: true, status: 200, json: async () => report(2) }))
    vi.stubGlobal('fetch', fetchMock)
    render(<QualityPanelGate runId="run-1" />)
    await waitFor(() => expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/capabilities'))).toBe(true))
    if (requested) expect(await screen.findByText('YAML parseado → 2')).toBeInTheDocument()
    else await act(async () => {})
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/quality'))).toBe(requested)
  })

  it('shares one capabilities request per run and never caches failures', async () => {
    let calls = 0
    vi.stubGlobal('fetch', vi.fn(async () => { calls += 1; if (calls === 1) throw new Error('offline'); return { ok: true, status: 200, json: async () => ({ milestone: false, quality_dashboard: true }) } }))
    expect(await fetchCapabilities('r')).toBeNull()
    const [a, b] = await Promise.all([fetchCapabilities('r'), fetchCapabilities('r')])
    expect(a).toEqual({ milestone: false, quality_dashboard: true })
    expect(b).toBe(a)
    expect(calls).toBe(2)
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => ({ milestone: 'yes' }) })))
    expect(await fetchCapabilities('malformed')).toBeNull()
  })

  it('ignores a late capabilities answer for a previous run', async () => {
    let resolveOld!: (v: unknown) => void
    const fetchMock = vi.fn((url: string) => {
      if (url.includes('/old/capabilities')) return new Promise(resolve => { resolveOld = resolve })
      if (url.includes('/new/capabilities')) return Promise.resolve({ ok: true, status: 200, json: async () => ({ milestone: false, quality_dashboard: false }) })
      return Promise.resolve({ ok: true, status: 200, json: async () => report(9) })
    })
    vi.stubGlobal('fetch', fetchMock)
    const view = render(<QualityPanelGate runId="old" />)
    view.rerender(<QualityPanelGate runId="new" />)
    await act(async () => {})
    await act(async () => { resolveOld({ ok: true, status: 200, json: async () => ({ milestone: false, quality_dashboard: true }) }) })
    expect(screen.queryByText('YAML parseado → 9')).toBeNull()
    expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith('/quality'))).toBe(false)
  })

  it('explains catalog drift between two compared runs', async () => {
    const comparison = {
      a: { run_id: 'run-1', report: report(2) }, b: { run_id: 'run-2', report: report(2) },
      corpus: { comparable: false, differences: ['catalog_snapshot'], missing: [],
        catalog_drift: { orderflow: { only_a: ['zone_live_5m'], only_b: [], only_a_count: 1, only_b_count: 0, shared_count: 577 } } },
      generation: { differences: ['model'], fields: { model: { a: 'x', b: 'y' } } },
    }
    vi.stubGlobal('fetch', vi.fn((url: string) => Promise.resolve(url.includes('/compare/')
      ? { ok: true, status: 200, json: async () => comparison } : { ok: true, status: 200, json: async () => report(2) })))
    render(<LLMQualityPanel runId="run-1" />)
    const input = await openCompare(2)
    fireEvent.change(input, { target: { value: 'run-2' } })
    fireEvent.click(screen.getByRole('button', { name: 'Comparar' }))
    expect(await screen.findByText(/Catálogo orderflow: 577 compartidos, 1 sólo en este run, 0 sólo en el otro/)).toBeInTheDocument()
    expect(screen.getByText(/zone_live_5m/)).toBeInTheDocument()
  })

  it('treats small live-catalog drift as comparable with an explicit caveat', async () => {
    const comparison = {
      a: { run_id: 'run-1', report: report(2) }, b: { run_id: 'run-2', report: report(4) },
      corpus: { comparable: 'catalog_drift', differences: ['catalog_snapshot'], missing: [], catalog_drift_fraction: 10 / 587, catalog_type_changes: 12,
        catalog_drift: { orderflow: { only_a: ['zone_live_5m'], only_b: [], only_a_count: 10, only_b_count: 0, shared_count: 577 } } },
      generation: { differences: ['model'], fields: { model: { a: 'x', b: 'y' } } },
    }
    vi.stubGlobal('fetch', vi.fn((url: string) => Promise.resolve(url.includes('/compare/')
      ? { ok: true, status: 200, json: async () => comparison } : { ok: true, status: 200, json: async () => report(2) })))
    render(<LLMQualityPanel runId="run-1" />)
    const input = await openCompare(2)
    fireEvent.change(input, { target: { value: 'run-2' } })
    fireEvent.click(screen.getByRole('button', { name: 'Comparar' }))
    expect(await screen.findByText(/Mismo corpus salvo deriva del catálogo en vivo \(claves dinámicas: 1,7 % de indicadores y 12 tipos inferidos del valor actual\)/)).toBeInTheDocument()
    expect(screen.getByText('YAML parseado: 2 → 4')).toBeInTheDocument()
  })
})
