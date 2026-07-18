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
