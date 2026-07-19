/**
 * StudyExplorer.test.jsx — spe-dynamic-conditional-probabilities coverage:
 * conditional (dynamic/sequential) cells (`cell_key` containing `|`) are
 * browsable under their own labeled sub-section, distinct from the base
 * cells, and clicking one fetches `/cells/{study_id}/{cell_key}` with the
 * `|`/`::` percent-encoded (Starlette decodes it server-side, but the wire
 * request itself must never send a raw `|`).
 *
 * Mirrors `ScenarioBoard.test.jsx`'s `_mockFetch` helper.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import StudyExplorer from './StudyExplorer'

function _mockFetch(routes) {
  return vi.fn(async (url) => {
    const path = typeof url === 'string' ? url : url.toString()
    for (const [pattern, handler] of Object.entries(routes)) {
      if (path.includes(pattern)) {
        const result = typeof handler === 'function' ? handler(path) : handler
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

const STUDY_B = {
  id: 'B',
  family: 'value_area',
  version: 'v1',
  description: 'Prior-day Value Area',
  min_n: 50,
  strata: [],
  required_features: [],
  lookback_policy: 'expanding',
}

const BOOK_INDEX_ENTRY = {
  book_id: 'B__2025-01-01_2026-06-30__abcd1234',
  study_id: 'B',
  study_version: 'v1',
  symbol: 'BTCUSDT',
  built_at: '2026-07-17T00:00:00Z',
  data_range: '2025-01-01_2026-06-30',
  code_hash: 'abcd1234',
  feature_hash: 'ffff0000',
  min_n: 50,
  book_path: 'data/probability_books/B/x.json',
  created_at: '2026-07-17T00:00:00Z',
}

const BASE_CELL = {
  cell_key: 'ABOVE_PRIOR_VAH__volume_z_high',
  filters: { opening_context: 'ABOVE_PRIOR_VAH', volume_z_bucket: 'high' },
  n: 120,
  outcomes: { p_hat: 0.62, ci_low: 0.55, ci_high: 0.68, method: 'wilson', n_success: 74 },
  descriptives: { mfe_bps: null, mae_bps: null, time_to_touch_min: null },
  status: 'OK',
}

const CONDITIONAL_CELL = {
  cell_key: 'va|onl_first::break_vah',
  filters: { context: 'va', precondition: 'onl_first', outcome_key: 'break_vah', conditional: true },
  n: 80,
  outcomes: { p_hat: 0.5, ci_low: 0.39, ci_high: 0.61, method: 'wilson', n_success: 40 },
  descriptives: { mfe_bps: null, mae_bps: null, time_to_touch_min: null },
  status: 'OK',
}

const BOOK_DETAIL = {
  book_id: BOOK_INDEX_ENTRY.book_id,
  study_id: 'B',
  study_version: 'v1',
  symbol: 'BTCUSDT',
  built_at: '2026-07-17T00:00:00Z',
  data_range: '2025-01-01_2026-06-30',
  code_hash: 'abcd1234',
  feature_hash: 'ffff0000',
  calendar_config: {},
  min_n: 50,
  cells: [BASE_CELL, CONDITIONAL_CELL],
  global_notes: [],
  pagination: { page: 1, page_size: 200, total_cells: 2 },
  disclaimer: 'read-only research tool',
}

function mockRoutes() {
  return {
    '/api/research/studies': { body: { studies: [STUDY_B] } },
    '/api/research/books?study_id=B': { body: { books: [BOOK_INDEX_ENTRY] } },
    [`/api/research/books/${BOOK_INDEX_ENTRY.book_id}`]: { body: BOOK_DETAIL },
    '/api/research/cells/B/': {
      body: {
        study_id: 'B',
        book_id: BOOK_INDEX_ENTRY.book_id,
        cell_key: CONDITIONAL_CELL.cell_key,
        filters: CONDITIONAL_CELL.filters,
        p_hat: 0.5,
        n: 80,
        ci: { low: 0.39, high: 0.61, method: 'wilson' },
        status: 'OK',
        study_version: 'v1',
        data_range: '2025-01-01_2026-06-30',
        descriptives: { mfe_bps: null, mae_bps: null, time_to_touch_min: null },
        event_sample: null,
        event_sample_note: 'aggregate-only',
        disclaimer: 'read-only research tool',
      },
    },
  }
}

describe('StudyExplorer — spe-dynamic-conditional-probabilities', () => {
  it('groups conditional cells (cell_key containing "|") under their own labeled sub-section', async () => {
    global.fetch = _mockFetch(mockRoutes())

    render(<StudyExplorer />)

    await waitFor(() => expect(screen.getByTestId('study-explorer-base-section')).toBeInTheDocument())
    expect(screen.getByTestId('cell-row-ABOVE_PRIOR_VAH__volume_z_high')).toBeInTheDocument()

    expect(screen.getByTestId('study-explorer-conditional-section')).toHaveTextContent(/condicionales/i)
    const conditionalRow = screen.getByTestId(`cell-row-${CONDITIONAL_CELL.cell_key}`)
    expect(conditionalRow).toBeInTheDocument()
    expect(conditionalRow).toHaveTextContent(/ya tocó ONL/)
    expect(conditionalRow).toHaveTextContent(/romper VAH/)
  })

  it('percent-encodes the "|"/"::" cell_key when fetching a conditional cell', async () => {
    const fetchMock = _mockFetch(mockRoutes())
    global.fetch = fetchMock

    render(<StudyExplorer />)

    await waitFor(() => expect(screen.getByTestId('study-explorer-conditional-section')).toBeInTheDocument())

    const user = userEvent.setup()
    await user.click(screen.getByTestId(`cell-row-${CONDITIONAL_CELL.cell_key}`))

    await waitFor(() => {
      const calledUrls = fetchMock.mock.calls.map((c) => String(c[0]))
      expect(calledUrls.some((u) => u.includes('/cells/B/va%7Conl_first%3A%3Abreak_vah'))).toBe(true)
      // Never a raw, unencoded "|" on the wire.
      expect(calledUrls.some((u) => u.includes('/cells/B/') && u.includes('|'))).toBe(false)
    })

    expect(await screen.findByTestId('cell-detail-conditional-note')).toHaveTextContent(/ya tocó ONL/)
    expect(screen.getByTestId('cell-detail-conditional-note')).toHaveTextContent(/romper VAH/)
  })
})

// spe-ui-upgrade — C: UX additions (tooltips/glossary, manual refresh,
// pagination surfaced from the API's `pagination` object).
describe('StudyExplorer — spe-ui-upgrade UX', () => {
  it('shows the P̂/N/CI/status glossary when the toggle is clicked', async () => {
    global.fetch = _mockFetch(mockRoutes())
    render(<StudyExplorer />)

    await waitFor(() => expect(screen.getByTestId('study-explorer-base-section')).toBeInTheDocument())

    expect(screen.queryByTestId('study-explorer-legend')).not.toBeInTheDocument()
    const user = userEvent.setup()
    await user.click(screen.getByTestId('study-explorer-legend-toggle'))

    const legend = screen.getByTestId('study-explorer-legend')
    expect(legend).toHaveTextContent(/frecuencia empírica/)
    expect(legend).toHaveTextContent(/tamaño de muestra/)
    expect(legend).toHaveTextContent(/wilson/)
    expect(legend).toHaveTextContent(/INSUFFICIENT_DATA/)
    expect(legend).toHaveTextContent(/confirmado/)
  })

  it('carries a title tooltip on the N/P̂/CI/status column headers', async () => {
    global.fetch = _mockFetch(mockRoutes())
    render(<StudyExplorer />)

    await waitFor(() => expect(screen.getByTestId('study-explorer-base-section')).toBeInTheDocument())

    for (const label of ['N', 'P̂', 'CI', 'status']) {
      const headers = screen.getAllByText(label)
      expect(headers.length).toBeGreaterThan(0)
      for (const h of headers) {
        expect(h.closest('th')).toHaveAttribute('title')
      }
    }
  })

  it('wires a manual refresh button to refetch the book', async () => {
    const fetchMock = _mockFetch(mockRoutes())
    global.fetch = fetchMock
    render(<StudyExplorer />)

    await waitFor(() => expect(screen.getByTestId('study-explorer-base-section')).toBeInTheDocument())

    const callsBefore = fetchMock.mock.calls.length
    const user = userEvent.setup()
    await user.click(screen.getByTestId('study-explorer-refresh'))

    await waitFor(() => expect(fetchMock.mock.calls.length).toBeGreaterThan(callsBefore))
  })

  it('surfaces pagination (prev/next + summary) instead of silently truncating a >page_size book', async () => {
    const manyCells = Array.from({ length: 200 }, (_, i) => ({
      cell_key: `CELL_${i}`,
      filters: { opening_context: 'ABOVE_PRIOR_VAH' },
      n: 100 + i,
      outcomes: { p_hat: 0.5, ci_low: 0.4, ci_high: 0.6, method: 'wilson', n_success: 50 },
      descriptives: { mfe_bps: null, mae_bps: null, time_to_touch_min: null },
      status: 'OK',
    }))
    const routes = mockRoutes()
    routes[`/api/research/books/${BOOK_INDEX_ENTRY.book_id}`] = {
      body: {
        ...BOOK_DETAIL,
        cells: manyCells,
        pagination: { page: 1, page_size: 200, total_cells: 450 },
      },
    }

    global.fetch = _mockFetch(routes)
    render(<StudyExplorer />)

    const pagination = await screen.findByTestId('study-explorer-pagination')
    expect(pagination).toBeInTheDocument()
    const summary = screen.getByTestId('study-explorer-pagination-summary')
    expect(summary).toHaveTextContent('1')
    expect(summary).toHaveTextContent('200')
    expect(summary).toHaveTextContent('450')
    expect(summary).toHaveTextContent(/página 1 de 3/)
  })

  it('does not render pagination controls when the book fits in one page', async () => {
    global.fetch = _mockFetch(mockRoutes())
    render(<StudyExplorer />)

    await waitFor(() => expect(screen.getByTestId('study-explorer-base-section')).toBeInTheDocument())
    expect(screen.queryByTestId('study-explorer-pagination')).not.toBeInTheDocument()
  })
})

// spe-ui-upgrade FRONT 2 (data-viz) — a compact P̂+CI bar per row, ADDITIONAL
// to the existing exact-number columns (never replacing them — table stays
// the "table view" alternative), plus the outcome-comparison chart in
// CellDetail once a context has >=2 sibling outcomes in the SAME book page.
describe('StudyExplorer — spe-ui-upgrade FRONT 2 data-viz', () => {
  it('renders a compact P̂+CI chart per row under a tooltip-carrying "gráfico" column, alongside the exact-number columns', async () => {
    global.fetch = _mockFetch(mockRoutes())
    render(<StudyExplorer />)

    await waitFor(() => expect(screen.getByTestId('study-explorer-base-section')).toBeInTheDocument())

    const headers = screen.getAllByText('gráfico')
    expect(headers.length).toBeGreaterThan(0)
    for (const h of headers) {
      expect(h.closest('th')).toHaveAttribute('title')
    }

    const row = screen.getByTestId(`cell-row-${BASE_CELL.cell_key}`)
    expect(row.querySelector('[data-testid="probability-ci-bar"]')).toBeInTheDocument()
    // Exact-number P̂/CI text columns are UNCHANGED (still present verbatim).
    expect(row).toHaveTextContent('62,0%')
    expect(row).toHaveTextContent('55,0%')
    expect(row).toHaveTextContent('68,0%')
  })

  it('renders a grouped outcome-comparison chart in CellDetail once the selected cell has sibling outcomes in the same book page', async () => {
    const siblingCell = {
      cell_key: 'ABOVE_PRIOR_VAH__break_only_one_va_extreme',
      filters: { opening_context: 'ABOVE_PRIOR_VAH', volume_z_bucket: 'high', outcome_key: 'break_only_one_va_extreme' },
      n: 120,
      outcomes: { p_hat: 0.4, ci_low: 0.31, ci_high: 0.49, method: 'wilson', n_success: 48 },
      descriptives: { mfe_bps: null, mae_bps: null, time_to_touch_min: null },
      status: 'OK',
    }
    const routes = mockRoutes()
    routes[`/api/research/books/${BOOK_INDEX_ENTRY.book_id}`] = {
      body: {
        ...BOOK_DETAIL,
        cells: [{ ...BASE_CELL, filters: { ...BASE_CELL.filters, outcome_key: 'break_both' } }, siblingCell, CONDITIONAL_CELL],
        pagination: { page: 1, page_size: 200, total_cells: 3 },
      },
    }
    routes['/api/research/cells/B/'] = {
      body: {
        study_id: 'B',
        book_id: BOOK_INDEX_ENTRY.book_id,
        cell_key: 'ABOVE_PRIOR_VAH__volume_z_high',
        filters: { opening_context: 'ABOVE_PRIOR_VAH', volume_z_bucket: 'high', outcome_key: 'break_both' },
        p_hat: 0.62,
        n: 120,
        ci: { low: 0.55, high: 0.68, method: 'wilson' },
        status: 'OK',
        study_version: 'v1',
        data_range: '2025-01-01_2026-06-30',
        descriptives: { mfe_bps: null, mae_bps: null, time_to_touch_min: null },
        event_sample: null,
        event_sample_note: 'aggregate-only',
        disclaimer: 'read-only research tool',
      },
    }
    global.fetch = _mockFetch(routes)
    render(<StudyExplorer />)

    await waitFor(() => expect(screen.getByTestId('study-explorer-base-section')).toBeInTheDocument())

    const user = userEvent.setup()
    await user.click(screen.getByTestId('cell-row-ABOVE_PRIOR_VAH__volume_z_high'))

    const comparison = await screen.findByTestId('outcome-comparison-bars')
    expect(comparison).toHaveTextContent('62,0%')
    expect(comparison).toHaveTextContent('40,0%')
  })
})

// spe-ui-explainers — explanatory detail: a human-readable study summary
// next to the picker, plus a shared "¿Cómo leo esto?" help panel (ADDITIONAL
// to the existing "¿Qué es P̂/N/CI?" legend, which stays unchanged).
describe('StudyExplorer — spe-ui-explainers', () => {
  it('shows a concise Spanish summary of the selected study', async () => {
    global.fetch = _mockFetch(mockRoutes())
    render(<StudyExplorer />)

    const summary = await screen.findByTestId('study-explorer-study-summary')
    expect(summary).toHaveTextContent(/Área de Valor del día previo/)
  })

  it('renders the "¿Cómo leo esto?" help panel hidden by default and toggles it open with the glossary', async () => {
    global.fetch = _mockFetch(mockRoutes())
    render(<StudyExplorer />)

    await waitFor(() => expect(screen.getByTestId('study-explorer-base-section')).toBeInTheDocument())
    expect(screen.queryByTestId('study-explorer-help-panel')).not.toBeInTheDocument()

    const user = userEvent.setup()
    await user.click(screen.getByTestId('study-explorer-help-toggle'))

    const panel = screen.getByTestId('study-explorer-help-panel')
    expect(panel).toHaveTextContent('ABOVE_PRIOR_VAH')
    expect(panel).toHaveTextContent(/tamaño de muestra/)
    expect(panel).toHaveTextContent(/Wilson 95/)

    // Existing focused legend is untouched — both can coexist.
    expect(screen.queryByTestId('study-explorer-legend')).not.toBeInTheDocument()
  })
})
