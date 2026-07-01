/**
 * ConfigPanel — pause/resume visibility per runType.
 *
 * Regression lock for fix-auto-subprocess-control FIX #6: AUTO runs are a
 * detached Nautilus subprocess with no pause/resume mechanism (backend now
 * rejects with HTTP 501 — see generator_routes.py _is_auto_run). The AUTO
 * pause/resume button block was removed from ConfigPanel; only STOP remains
 * for runType === 'auto'. LLM runs keep their pause/resume block untouched.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

function _mockFetch() {
  // Never-resolving-enough mock: ConfigPanel fires a couple of fetches on
  // mount (data-range, llm providers/models). None of them matter for this
  // test — just avoid "fetch is not defined" / unhandled rejections.
  return vi.fn(async () => ({
    ok: true,
    status: 200,
    json: async () => ({}),
  }))
}

describe('ConfigPanel — pause/resume visibility', () => {
  const initialState = useGeneratorStore.getState()

  beforeEach(() => {
    global.fetch = _mockFetch()
  })

  afterEach(() => {
    vi.restoreAllMocks()
    useGeneratorStore.setState(initialState, true)
  })

  it('runType=auto: NO renderiza PAUSAR/REANUDAR, solo DETENER', () => {
    useGeneratorStore.setState({
      status: 'generating',
      runType: 'auto',
      runId: 'gen_1234567890',
    })
    render(<ConfigPanel />)
    expect(screen.queryByText(/PAUSAR/)).not.toBeInTheDocument()
    expect(screen.queryByText(/REANUDAR/)).not.toBeInTheDocument()
    expect(screen.getByText(/DETENER/)).toBeInTheDocument()
  })

  it('runType=auto + status=paused: sigue sin PAUSAR/REANUDAR (AUTO nunca puede llegar a paused, pero el guard debe sostenerse igual)', () => {
    useGeneratorStore.setState({
      status: 'paused',
      runType: 'auto',
      runId: 'gen_1234567890',
    })
    render(<ConfigPanel />)
    expect(screen.queryByText(/PAUSAR/)).not.toBeInTheDocument()
    expect(screen.queryByText(/REANUDAR/)).not.toBeInTheDocument()
    expect(screen.getByText(/DETENER/)).toBeInTheDocument()
  })

  it('runType=llm: SI renderiza PAUSAR (running) y DETENER', () => {
    useGeneratorStore.setState({
      status: 'generating',
      runType: 'llm',
      runId: 'llm_abc123',
    })
    render(<ConfigPanel />)
    expect(screen.getByText(/PAUSAR/)).toBeInTheDocument()
    expect(screen.getByText(/DETENER/)).toBeInTheDocument()
  })

  it('runType=llm + status=paused: SI renderiza REANUDAR', () => {
    useGeneratorStore.setState({
      status: 'paused',
      runType: 'llm',
      runId: 'llm_abc123',
    })
    render(<ConfigPanel />)
    expect(screen.getByText(/REANUDAR/)).toBeInTheDocument()
  })
})
