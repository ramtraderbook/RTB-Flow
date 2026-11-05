import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import JobLifecyclePanel from './JobLifecyclePanel'
import { useRobustnessJob } from './useRobustnessJob'

const reply = (body, status = 200) => ({
  ok: status === 200,
  status,
  json: async () => body,
})

function HistoryHarness() {
  const ctrl = useRobustnessJob({
    basePath: '/api/robustness', storageKey: 'test-history', jobLabel: 'Test',
  })
  return <>
    <button onClick={() => ctrl.refreshJobs()}>Refresh history</button>
    <JobLifecyclePanel ctrl={ctrl} metaKey="source_dir" />
  </>
}

describe('Robustness history availability', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('does not claim an empty history before the first response', () => {
    vi.stubGlobal('fetch', vi.fn(() => new Promise(() => {})))
    render(<HistoryHarness />)
    expect(screen.getByText('Cargando historial…')).toBeInTheDocument()
    expect(screen.queryByText('Todavía no hay ejecuciones registradas.')).not.toBeInTheDocument()
  })

  it.each(['HTTP', 'network'])('distinguishes a %s failure from an empty history', async (failure) => {
    const fetchMock = vi.fn()
    if (failure === 'HTTP') fetchMock.mockResolvedValue(reply({}, 503))
    else fetchMock.mockRejectedValue(new Error('network unavailable'))
    vi.stubGlobal('fetch', fetchMock)
    render(<HistoryHarness />)
    expect(await screen.findByRole('alert')).toHaveTextContent('No se pudo cargar el historial:')
    expect(screen.getByRole('alert')).toHaveTextContent(failure === 'HTTP' ? 'HTTP 503' : 'network unavailable')
    expect(screen.queryByText('Todavía no hay ejecuciones registradas.')).not.toBeInTheDocument()
    expect(screen.queryByText('Cargando historial…')).not.toBeInTheDocument()
    expect(screen.queryByTestId('job-progress')).not.toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledWith('/api/robustness/jobs')
  })

  it('retains prior rows on failure and shows confirmed empty history after recovery', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(reply([{ job_id: 'history-1', status: 'done', source_dir: 'fixture/run', created_at: '2026-01-01T00:00:00Z' }]))
      .mockResolvedValueOnce(reply({}, 503))
      .mockResolvedValueOnce(reply([]))
    vi.stubGlobal('fetch', fetchMock)
    const user = userEvent.setup()
    render(<HistoryHarness />)
    expect(await screen.findByText('fixture/run')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Cargar' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: 'Refresh history' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('Mostrando el último historial disponible.')
    expect(screen.getByText('fixture/run')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Cargar' })).toBeEnabled()
    await user.click(screen.getByRole('button', { name: 'Refresh history' }))
    expect(await screen.findByText('Todavía no hay ejecuciones registradas.')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByText('fixture/run')).not.toBeInTheDocument()
    expect(fetchMock).toHaveBeenCalledTimes(3)
  })
})
