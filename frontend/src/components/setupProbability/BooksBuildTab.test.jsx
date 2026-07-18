/**
 * BooksBuildTab.test.jsx — spe-ui-upgrade coverage: the `source` selector
 * (`klines | klines+flow | cache`, `research_routes.py::BookBuildBody.
 * source`, already accepted server-side but unreachable from this form)
 * defaults to "klines" and is sent verbatim on `POST /books/build`.
 *
 * Mirrors `ScenarioBoard.test.jsx`'s `_mockFetch` helper.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import BooksBuildTab from './BooksBuildTab'

function _mockFetch(routes) {
  return vi.fn(async (url, init) => {
    const path = typeof url === 'string' ? url : url.toString()
    for (const [pattern, handler] of Object.entries(routes)) {
      if (path.includes(pattern)) {
        const result = typeof handler === 'function' ? handler(path, init) : handler
        return {
          ok: result.ok ?? true,
          status: result.status ?? 200,
          json: async () => result.body ?? result,
        }
      }
    }
    throw new Error(`No mock for ${path}`)
  })
}

beforeEach(() => {
  localStorage.clear()
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('BooksBuildTab — spe-ui-upgrade source selector', () => {
  it('defaults the source selector to "klines"', () => {
    global.fetch = _mockFetch({
      '/api/research/studies': { body: { studies: [] } },
      '/api/research/jobs': { body: [] },
    })

    render(<BooksBuildTab />)

    expect(screen.getByLabelText('Fuente:')).toHaveValue('klines')
  })

  it('sends the selected source on POST /books/build', async () => {
    const fetchMock = _mockFetch({
      '/api/research/studies': { body: { studies: [] } },
      '/api/research/jobs': { body: [] },
      '/api/research/books/build': {
        body: { job_id: 'probbook_1_abcdef', status: 'running', study_id: 'B' },
      },
    })
    global.fetch = fetchMock

    const user = userEvent.setup()
    render(<BooksBuildTab />)

    await user.selectOptions(screen.getByLabelText('Fuente:'), 'klines+flow')
    await user.type(screen.getByLabelText('Desde:'), '2026-01-01')
    await user.type(screen.getByLabelText('Hasta:'), '2026-02-01')
    await user.click(screen.getByRole('button', { name: 'Construir libro' }))

    const buildCall = fetchMock.mock.calls.find((c) => String(c[0]).includes('/books/build'))
    expect(buildCall).toBeTruthy()
    const body = JSON.parse(buildCall[1].body)
    expect(body.source).toBe('klines+flow')
  })
})

// spe-ui-explainers — explanatory detail: expanded onboarding copy, field
// tooltips, and the shared "¿Cómo leo esto?" help panel. Non-invasive (help
// panel hidden by default) and purely additive.
describe('BooksBuildTab — spe-ui-explainers', () => {
  it('explains what the module does and when a trader actually needs it', () => {
    global.fetch = _mockFetch({
      '/api/research/studies': { body: { studies: [] } },
      '/api/research/jobs': { body: [] },
    })

    render(<BooksBuildTab />)

    expect(screen.getByText(/Normalmente/)).toHaveTextContent(/NO/)
    expect(screen.getByText(/se reconstruyen solos al cierre de cada día/)).toBeInTheDocument()
  })

  it('carries tooltips on Estudio/Seed/min_n fields', () => {
    global.fetch = _mockFetch({
      '/api/research/studies': { body: { studies: [] } },
      '/api/research/jobs': { body: [] },
    })

    render(<BooksBuildTab />)

    expect(screen.getByLabelText('Estudio:')).toBeInTheDocument()
    expect(screen.getByText('Estudio:')).toHaveAttribute('title')
    expect(screen.getByText('Seed:')).toHaveAttribute('title')
    expect(screen.getByText('min_n:')).toHaveAttribute('title')
  })

  it('renders the "¿Cómo leo esto?" help panel hidden by default and toggles it open with the glossary', async () => {
    global.fetch = _mockFetch({
      '/api/research/studies': { body: { studies: [] } },
      '/api/research/jobs': { body: [] },
    })

    render(<BooksBuildTab />)

    expect(screen.queryByTestId('books-build-help-panel')).not.toBeInTheDocument()

    const user = userEvent.setup()
    await user.click(screen.getByTestId('books-build-help-toggle'))

    const panel = screen.getByTestId('books-build-help-panel')
    expect(panel).toHaveTextContent(/tamaño de muestra/)
    expect(panel).toHaveTextContent(/Wilson 95/)
  })
})
