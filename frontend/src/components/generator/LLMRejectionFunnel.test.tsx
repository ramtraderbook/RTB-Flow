import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import LLMResultsPanel from './LLMResultsPanel'
import LLMIterationsTable from './LLMIterationsTable'
import { useGeneratorStore } from '../../hooks/useGenerator'

const captureCost = vi.hoisted(() => vi.fn())
vi.mock('./live/LiveKpis', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./live/LiveKpis')>()
  return { ...actual, default: (props: Parameters<typeof actual.default>[0]) => {
    captureCost(props.cost)
    return actual.default(props)
  } }
})

const initial = useGeneratorStore.getState()
const ok = (data: unknown) => ({ ok: true, status: 200, json: async () => data }) as Response
const funnel = {
  attempts: 4, in_progress: 0, skipped: 0, unclassified: 0, candidates: 1,
  stages: [
    { stage: 'llm_response', entered: 4, rejected: 0 }, { stage: 'parse', entered: 4, rejected: 1 },
    { stage: 'validation', entered: 3, rejected: 0 }, { stage: 'backtest', entered: 3, rejected: 0 },
    { stage: 'screening', entered: 3, rejected: 2 },
  ],
  by_rejection_layer: { parse: 1 }, by_screening_rule: { min_trades: 1, financial_prefilter: 1 },
}

beforeEach(() => {
  useGeneratorStore.setState({ ...initial, runId: 'r1', runType: 'llm', status: 'completed',
    llmIterations: [], llmTopResults: [] }, true)
})
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

describe('LLM rejection funnel and polling', () => {
  it.each([
    [{}, {}, undefined],
    [{ total_cost_usd: 2 }, {}, 2],
    [{ total_cost_usd: 2 }, { total_cost_usd: null }, null],
    [{ total_cost_usd: 2 }, { total_cost_usd: 0 }, 0],
    [{ total_cost_usd: null }, {}, null],
  ])('projects the authoritative total cost from history and status', async (history, statusDto, expected) => {
    captureCost.mockClear()
    useGeneratorStore.setState({ llmHistory: [{ run_id: 'r1', ...history }] })
    vi.stubGlobal('fetch', vi.fn(async (url: string) => ok(url.endsWith('/status')
      ? { status: 'completed', model: 'cost-test-model', ...statusDto } : url.endsWith('/funnel') ? funnel : [])))
    render(<LLMResultsPanel section="live" />)
    await screen.findAllByText(/cost-test-model/)
    expect(captureCost).toHaveBeenLastCalledWith(expected)
  })

  it('labels screening counts and the filter as Cribado candidates', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => ok(url.endsWith('/status')
      ? { status: 'completed', target_passed: 3, passed_count: 1 }
      : url.endsWith('/funnel') ? funnel : [])))
    render(<LLMResultsPanel />)
    expect(await screen.findByText('Objetivo: 1/3 candidatas de Cribado')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'Solo candidatas de Cribado' })).toBeInTheDocument()
  })

  it('shows the per-stage funnel and the Cribado rules that rejected strategies', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => ok(url.endsWith('/funnel') ? funnel
      : url.endsWith('/status') ? { status: 'completed' } : [])))
    render(<LLMResultsPanel />)
    const section = await screen.findByRole('region', { name: 'Embudo de iteraciones' })
    expect(section).toHaveTextContent('Parse YAML')
    expect(section).toHaveTextContent('Cribado')
    expect(section).toHaveTextContent('Mínimo de trades: 1')
    expect(section).toHaveTextContent('Prefiltro financiero (aprox.): 1')
    expect(section).toHaveTextContent('Candidatas: 1')
  })

  it('makes a failed status poll visible and retries on request', async () => {
    let statusCalls = 0
    const fetcher = vi.fn(async (url: string) => {
      if (url.endsWith('/status')) {
        statusCalls += 1
        return statusCalls === 1 ? ({ ok: false, status: 503, json: async () => ({}) }) as Response
          : ok({ status: 'completed' })
      }
      return ok(url.endsWith('/funnel') ? funnel : [])
    })
    vi.stubGlobal('fetch', fetcher)
    render(<LLMResultsPanel />)
    expect(await screen.findByRole('alert')).toHaveTextContent('HTTP 503')
    fireEvent.click(screen.getByRole('button', { name: 'Reintentar' }))
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    expect(statusCalls).toBe(2)
  })

  it('keeps the error visible until a retry actually succeeds', async () => {
    let statusCalls = 0
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url.endsWith('/status')) {
        statusCalls += 1
        if (statusCalls === 1) return ({ ok: false, status: 503, json: async () => ({}) }) as Response
        return await new Promise<Response>(() => {})
      }
      return ok(url.endsWith('/funnel') ? funnel : [])
    }))
    render(<LLMResultsPanel />)
    expect(await screen.findByRole('alert')).toHaveTextContent('HTTP 503')
    fireEvent.click(screen.getByRole('button', { name: 'Reintentar' }))
    expect(screen.getByRole('alert')).toHaveTextContent('HTTP 503')
  })

  it('surfaces a failed iterations poll even when the status poll succeeds', async () => {
    let iterationCalls = 0
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url.includes('/iterations')) {
        iterationCalls += 1
        return iterationCalls === 1 ? ({ ok: false, status: 500, json: async () => ({}) }) as Response : ok([])
      }
      return ok(url.endsWith('/funnel') ? funnel : url.endsWith('/status') ? { status: 'completed' } : [])
    }))
    render(<LLMResultsPanel />)
    expect(await screen.findByRole('alert')).toHaveTextContent('iteraciones (HTTP 500)')
    fireEvent.click(screen.getByRole('button', { name: 'Reintentar' }))
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
  })

  it('shows one iterations alert in each active view and retries it', async () => {
    let failing = true
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url.includes('/iterations') && failing) return ({ ok: false, status: 500, json: async () => ({}) }) as Response
      return ok(url.endsWith('/funnel') ? funnel : url.endsWith('/status') ? { status: 'completed' } : [])
    }))
    const view = render(<LLMResultsPanel section="live" />)
    expect(await screen.findByRole('alert')).toHaveTextContent('iteraciones (HTTP 500)')
    expect(screen.getAllByRole('alert')).toHaveLength(1)
    view.rerender(<LLMResultsPanel section="results" />)
    expect(screen.getAllByRole('alert')).toHaveLength(1)
    expect(screen.getByRole('alert')).toHaveTextContent('iteraciones (HTTP 500)')
    expect(screen.getByText('No se pudieron cargar las iteraciones; cantidad de candidatas no disponible.')).toBeVisible()
    expect(view.container.querySelectorAll('[role="alert"]')).toHaveLength(1)
    expect(screen.getByRole('alert')).toContainElement(screen.getByRole('button', { name: 'Reintentar' }))
    view.rerender(<LLMResultsPanel />)
    expect(screen.getAllByRole('alert')).toHaveLength(1)
    expect(view.container.querySelectorAll('[role="alert"]')).toHaveLength(1)
    expect(screen.getByText('No se pudieron cargar las iteraciones; cantidad de candidatas no disponible.')).toBeVisible()
    failing = false
    fireEvent.click(screen.getByRole('button', { name: 'Reintentar' }))
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
  })

  it('retries a failed unfiltered iterations fetch and clears the alert on success', async () => {
    let calls = 0
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url.includes('/iterations?only_passed=false')) {
        calls += 1
        return calls === 1 ? ({ ok: false, status: 502, json: async () => ({}) }) as Response : ok([])
      }
      return ok(url.endsWith('/funnel') ? funnel : url.endsWith('/status') ? { status: 'completed' } : [])
    }))
    render(<LLMResultsPanel />)
    expect(await screen.findByRole('alert')).toHaveTextContent('HTTP 502')
    fireEvent.click(screen.getByRole('button', { name: 'Reintentar' }))
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    expect(calls).toBe(2)
  })

  it('makes a failed funnel poll visible, but not a missing endpoint on an older backend', async () => {
    let funnelCalls = 0
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url.endsWith('/funnel')) {
        funnelCalls += 1
        return funnelCalls === 1 ? ({ ok: false, status: 500, json: async () => ({}) }) as Response : ok(funnel)
      }
      return ok(url.endsWith('/status') ? { status: 'completed' } : [])
    }))
    const view = render(<LLMResultsPanel />)
    expect(await screen.findByRole('alert')).toHaveTextContent('embudo (HTTP 500)')
    fireEvent.click(screen.getByRole('button', { name: 'Reintentar' }))
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
    view.unmount()
    vi.stubGlobal('fetch', vi.fn(async (url: string) => (url.endsWith('/funnel')
      ? ({ ok: false, status: 404, json: async () => ({}) }) as Response
      : ok(url.endsWith('/status') ? { status: 'completed' } : []))))
    render(<LLMResultsPanel />)
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('drops the previous run funnel when switching to another finished run from history', async () => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (url.includes('/runs/r2/funnel')) return ({ ok: false, status: 503, json: async () => ({}) }) as Response
      return ok(url.endsWith('/funnel') ? funnel : url.endsWith('/status') ? { status: 'completed' } : [])
    }))
    render(<LLMResultsPanel />)
    expect(await screen.findByRole('region', { name: 'Embudo de iteraciones' })).toHaveTextContent('Candidatas: 1')
    act(() => { useGeneratorStore.setState({ runId: 'r2', status: 'completed' }) })
    expect(await screen.findByRole('alert')).toHaveTextContent('embudo (HTTP 503)')
    expect(screen.queryByRole('region', { name: 'Embudo de iteraciones' })).not.toBeInTheDocument()
  })

  it('never calls classic run endpoints for a milestone run without a classic ledger', async () => {
    useGeneratorStore.setState({ runId: 'm1', runType: 'milestone' })
    const fetcher = vi.fn(async (_url: string) => ok({ state: 'VALIDATED', shortlist: [] }))
    vi.stubGlobal('fetch', fetcher)
    render(<LLMResultsPanel />)
    await waitFor(() => expect(fetcher).toHaveBeenCalledWith('/api/generator/llm/milestones/m1'))
    expect(screen.queryByRole('checkbox', { name: 'Solo candidatas de Cribado' })).not.toBeInTheDocument()
    expect(screen.queryByText('Este carril no lista filas de iteraciones clásicas.')).not.toBeInTheDocument()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Iteraciones clásicas' }))
    expect(screen.getByText('Este carril no lista filas de iteraciones clásicas.')).toBeVisible()
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(fetcher.mock.calls.some(([url]) => String(url) === '/api/generator/llm/runs/m1/archive')).toBe(true)
    expect(fetcher.mock.calls.some(([url]) => String(url).includes('/llm/runs/') && String(url) !== '/api/generator/llm/runs/m1/archive')).toBe(false)
  })

  it('clears the previous history funnel and ignores its late response', async () => {
    let resolveOld!: (response: Response) => void
    vi.stubGlobal('fetch', vi.fn((url: string) => {
      if (url.includes('/r1/funnel')) return new Promise<Response>((resolve) => { resolveOld = resolve })
      if (url.includes('/r2/funnel')) return Promise.resolve(ok({ ...funnel, candidates: 9 }))
      return Promise.resolve(ok(url.endsWith('/status') ? { status: 'completed' } : []))
    }))
    render(<LLMResultsPanel />)
    await waitFor(() => expect(resolveOld).toBeDefined())
    useGeneratorStore.setState({ runId: 'r2' })
    expect(await screen.findByText('Candidatas: 9')).toBeInTheDocument()
    resolveOld(ok(funnel))
    await new Promise((resolve) => setTimeout(resolve, 20))
    expect(screen.getByText('Candidatas: 9')).toBeInTheDocument()
  })

  it('shows the exact rejecting rule on each iteration row', () => {
    render(<LLMIterationsTable iterations={[
      { id: 1, iteration: 1, outcome: 'fail_fitness', strategy_name: 'a',
        fitness_json: { screening_evidence: { activity_gate: { verdict: 'rejected', rule: 'min_trades', observed: 3, required: 5 } } } },
      { id: 2, iteration: 2, outcome: 'fail_parse', strategy_name: 'b', rejection_layer: 'parse',
        rejection_details: { layer: 'parse', summary: 'YAML inválido' } },
    ]} />)
    expect(screen.getByText('Actividad min_trades: 3 (requerido 5)')).toBeInTheDocument()
    expect(screen.getByText('Parse: YAML inválido')).toBeInTheDocument()
  })
})
