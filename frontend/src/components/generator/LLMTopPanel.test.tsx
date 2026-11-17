import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import LLMTopPanel from './LLMTopPanel'
import LLMReasoningPanel from './LLMReasoningPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'
import { validateWithFreshReplay } from '../../utils/freshReplayValidation'
import { resetReplayValidations } from '../../utils/replayValidationStore'

vi.mock('../../utils/freshReplayValidation', async (original) => ({
  ...await original<typeof import('../../utils/freshReplayValidation')>(),
  validateWithFreshReplay: vi.fn(),
}))

const candidate = { strategy_id: 42, strategy_name: 'Alpha', rank: 1 }
const detail = { id: 42, run_id: 'original-run', strategy_name: 'Alpha', yaml_content: 'name: Alpha', metrics: { profit_factor: 1.25 }, equity_curve_json: [], exit_reasons_json: {} }

describe('shortlist actions', () => {
  it('labels an empty shortlist as Cribado candidates', () => {
    render(<LLMTopPanel topResults={[]} />)
    expect(screen.getByText('Sin candidatas de Cribado aún.')).toBeInTheDocument()
  })
  beforeEach(() => {
    resetReplayValidations()
    useGeneratorStore.setState({ runType: 'milestone', toast: null })
    vi.mocked(validateWithFreshReplay).mockReset()
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => detail })))
  })

  it('loads persisted detail and keeps the original run identity across navigation without duplicate Replay', async () => {
    let finish: (value: any) => void = () => {}
    vi.mocked(validateWithFreshReplay).mockImplementation(() => new Promise((resolve) => { finish = resolve }))
    render(<LLMTopPanel topResults={[candidate]} />)
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    expect(await screen.findByText('Métricas del Cribado aproximadas; no constituyen aprobación financiera.')).toBeInTheDocument()
    expect(fetch).toHaveBeenCalledWith('/api/generator/strategies/42')
    fireEvent.click(screen.getByRole('button', { name: 'Validar con Replay completo' }))
    expect(validateWithFreshReplay).toHaveBeenCalledWith(expect.objectContaining({ strategyId: 42, runId: 'original-run' }))
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    expect(await screen.findByRole('button', { name: 'Validar con Replay completo' })).toBeDisabled()
    expect(validateWithFreshReplay).toHaveBeenCalledTimes(1)
    finish({ freshRunId: 'fresh', replayApproval: { verdict: 'APPROVED', checks: [] } })
    expect(await screen.findByText('APROBADA · Replay completo')).toBeInTheDocument()
  })

  it('preserves classic selection even when the iteration has a strategy id', () => {
    useGeneratorStore.setState({ runType: 'llm' })
    const select = vi.fn()
    render(<LLMTopPanel topResults={[candidate]} onSelectIteration={select} />)
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    expect(select).toHaveBeenCalledWith(candidate)
    expect(fetch).not.toHaveBeenCalled()
  })

  it('saves the persisted iteration strategy with the existing API and feedback', async () => {
    vi.mocked(fetch).mockImplementation(async (url) => {
      if (String(url).endsWith('/search-risk')) return { ok: false, status: 503 } as Response
      if (String(url).endsWith('/save')) return { ok: true, json: async () => ({ path: 'strategy.yaml' }) } as Response
      return { ok: true, json: async () => detail } as Response
    })
    render(<LLMReasoningPanel iteration={{ ...candidate, run_id: 'original-run', outcome: 'pass' }} />)
    fireEvent.click(await screen.findByRole('button', { name: /guardar estrategia/i }))
    await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/generator/strategies/42/save', { method: 'POST' }))
    await waitFor(() => expect(useGeneratorStore.getState().toast?.msg).toContain('strategy.yaml'))
    expect(vi.mocked(fetch).mock.calls.filter(([url]) => !String(url).endsWith('/search-risk') && !String(url).endsWith('/research'))).toHaveLength(2)
    expect(screen.getByText('Riesgo de búsqueda: sin evidencia disponible.')).toBeInTheDocument()
  })

  it('never saves a rejected strategy and explains unavailable detail', async () => {
    let unavailable = false
    vi.mocked(fetch).mockImplementation(async (url) => {
      if (String(url).endsWith('/search-risk')) return { ok: false, status: 503 } as Response
      if (unavailable) return { ok: false, status: 404 } as Response
      return { ok: true, json: async () => ({ ...detail, fitness_json: { replay_approval: { verdict: 'REJECTED', checks: [] } } }) } as Response
    })
    const view = render(<LLMTopPanel topResults={[candidate]} />)
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    expect(await screen.findByText('RECHAZADA · Replay completo')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /guardar/i })).toBeDisabled()
    expect(vi.mocked(fetch).mock.calls.filter(([url]) => !String(url).endsWith('/search-risk') && !String(url).endsWith('/research'))).toHaveLength(1)
    expect(screen.getByText('Riesgo de búsqueda: sin evidencia disponible.')).toBeInTheDocument()
    view.unmount()
    unavailable = true
    render(<LLMTopPanel topResults={[candidate]} />)
    fireEvent.click(screen.getByRole('button', { name: /detalle.*Alpha/i }))
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(/no.*disponible/i))
    expect(screen.queryByRole('button', { name: /validar con replay/i })).not.toBeInTheDocument()
    expect(vi.mocked(fetch).mock.calls.filter(([url]) => !String(url).endsWith('/search-risk') && !String(url).endsWith('/research'))).toHaveLength(2)
  })
})
