import { it, expect, vi, afterEach } from 'vitest'
import { render, screen, waitFor, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import CampaignPage from '../../pages/CampaignPage'

const row = id => ({ campaign_id: 'camp 1', candidate_id: id, state: 'IDEA', latest_gate: null,
  configurations: [], integrity_checked: false })
const response = body => ({ ok: true, status: 200, json: async () => body })
function setup() {
  vi.stubGlobal('fetch', vi.fn(async input => {
    const url = new URL(input, 'http://localhost')
    if (!url.pathname.endsWith('/page')) return response([row('legacy-unbounded')])
    const page = Number(url.searchParams.get('page'))
    const q = url.searchParams.get('q')
    return response({ items: [row(q || 'candidate-' + page)], page, page_size: 25, total: 2500, total_pages: 100 })
  }))
  return userEvent.setup()
}
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); window.history.replaceState(null, '', '/') })

it('requests bounded pages and links exact evaluations instead of loading the full index', async () => {
  const user = setup()
  render(<CampaignPage />)
  expect(await screen.findByText('candidate-1')).toBeInTheDocument()
  expect(screen.queryByText('legacy-unbounded')).not.toBeInTheDocument()
  expect(screen.getByRole('link', { name: /Informe completo/ })).toHaveAttribute('href', '/campaigns/camp%201/candidates/candidate-1/report')
  expect(screen.getByRole('button', { name: 'Anterior' })).toBeDisabled()
  await user.click(screen.getByRole('button', { name: 'Siguiente' }))
  expect(await screen.findByText('candidate-2')).toBeInTheDocument()
  expect(screen.queryByText('candidate-1')).not.toBeInTheDocument()
  expect(new URL(fetch.mock.lastCall[0], 'http://localhost').searchParams.get('page')).toBe('2')
})

it('submits search explicitly and resets paging when filtering or ordering', async () => {
  const user = setup()
  render(<CampaignPage />)
  await screen.findByText('candidate-1')
  await user.click(screen.getByRole('button', { name: 'Siguiente' }))
  await screen.findByText('candidate-2')
  const before = fetch.mock.calls.length
  await user.type(screen.getByRole('searchbox'), 'alpha%')
  expect(fetch.mock.calls).toHaveLength(before)
  await user.click(screen.getByRole('button', { name: 'Buscar' }))
  await screen.findByText('alpha%')
  let params = new URL(fetch.mock.lastCall[0], 'http://localhost').searchParams
  expect(params.get('q')).toBe('alpha%')
  expect(params.get('page')).toBe('1')
  await user.selectOptions(screen.getByLabelText('Estado del candidato'), 'IDEA')
  await waitFor(() => expect(new URL(fetch.mock.lastCall[0], 'http://localhost').searchParams.get('state')).toBe('IDEA'))
  await user.selectOptions(screen.getByLabelText('Orden de creación'), 'oldest')
  await waitFor(() => expect(new URL(fetch.mock.lastCall[0], 'http://localhost').searchParams.get('sort')).toBe('oldest'))
})

it('ignores superseded reads and restores results from the report return URL', async () => {
  const user = setup()
  window.history.replaceState(null, '', '/campaigns?view=results')
  let finish
  fetch.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
  render(<CampaignPage />)
  expect(screen.getByRole('button', { name: 'Resultados' })).toHaveAttribute('aria-pressed', 'true')
  await user.type(screen.getByRole('searchbox'), 'current')
  await user.click(screen.getByRole('button', { name: 'Buscar' }))
  await screen.findByText('current')
  await act(async () => finish(response({ items: [row('stale')], page: 1, page_size: 25, total: 1, total_pages: 1 })))
  expect(screen.queryByText('stale')).not.toBeInTheDocument()
  expect(screen.getByText('current')).toBeInTheDocument()
})
