/**
 * ConfigPanel — pause/resume visibility per runType.
 *
 * Regression lock for fix-auto-subprocess-control FIX #6, extended by
 * JD Round 3 G2: AUTO and MANUAL runs are both a detached Nautilus subprocess
 * with no pause/resume mechanism (backend rejects both with HTTP 501 — see
 * generator_routes.py _is_subprocess_run). ConfigPanel's pause/resume button
 * block only renders for runType === 'llm' — AUTO and MANUAL both fall
 * through to STOP-only, which already covered MANUAL correctly before this
 * round (the button condition was never AUTO-only). This file locks that
 * MANUAL stays hidden too, not just AUTO.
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

  it('runType=manual: NO renderiza PAUSAR/REANUDAR, solo DETENER (JD Round 3 G2)', () => {
    useGeneratorStore.setState({
      status: 'generating',
      runType: 'manual',
      runId: 'gen_manual_1234567890',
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
