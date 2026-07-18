/**
 * ScenarioBoard.test.jsx — covers the three honesty invariants required for
 * Batch 4 (SCOPE): (a) an OK cell renders P̂/N/CI, (b) INSUFFICIENT_DATA
 * renders the explicit badge and never a fabricated P̂, (c) a stale live
 * context renders the stale badge instead of a guessed classification.
 *
 * Mirrors RobustnessPage.test.jsx's `_mockFetch` helper and the
 * setInterval-spy pattern (useLiveScenarios polls every 15s via
 * setInterval — the spy prevents a real background interval from leaking
 * across tests while the FIRST load still runs as a plain awaited fetch on
 * mount, so no fake timers are needed to observe it).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import ScenarioBoard from './ScenarioBoard'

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

const FRESH_CONTEXT = {
  symbol: 'BTCUSDT',
  degraded: false,
  degraded_reason: null,
  price_basis: 'current_price',
  price: 95000,
  opening_context: 'ABOVE_PRIOR_VAH',
  prior_vah: 94500,
  prior_val: 93000,
  prior_vpoc: 93800,
  volume_z_bucket: 'high',
  delta_z_bucket: 'neutral',
}

const STALE_CONTEXT = {
  symbol: 'BTCUSDT',
  degraded: true,
  degraded_reason: 'registry snapshot is stale or WS is reconnecting',
  price_basis: 'current_price',
  price: null,
  opening_context: null,
  prior_vah: null,
  prior_val: null,
  prior_vpoc: null,
  volume_z_bucket: null,
  delta_z_bucket: null,
}

beforeEach(() => {
  // Prevent the real 15s poll interval from firing/leaking during tests —
  // the initial load already runs as a plain awaited fetch on mount.
  vi.spyOn(globalThis, 'setInterval').mockImplementation(() => 999)
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('ScenarioBoard', () => {
  it('renders P̂, N and CI (European format) for an OK cell', async () => {
    global.fetch = _mockFetch({
      '/api/research/live/scenarios': {
        body: {
          context: FRESH_CONTEXT,
          scenarios: [
            {
              cell_key: 'above_prior_vah__volume_z_high',
              filters: { opening_context: 'ABOVE_PRIOR_VAH', volume_z_bucket: 'high' },
              n: 120,
              p_hat: 0.62,
              ci: { low: 0.55, high: 0.68, method: 'wilson' },
              status: 'OK',
              confirmation: 'confirmed',
              study_id: 'B',
              study_version: 'v1',
              data_range: '2025-01-01_2026-06-30',
              book_id: 'B__2025-01-01_2026-06-30__abcd1234',
            },
          ],
          disclaimer: 'read-only research tool',
        },
      },
    })

    render(<ScenarioBoard />)

    expect(await screen.findByText('62,0%')).toBeInTheDocument()
    expect(screen.getByText(/N = 120/)).toBeInTheDocument()
    expect(screen.getByText(/55,0%/)).toBeInTheDocument()
    expect(screen.getByText(/68,0%/)).toBeInTheDocument()
    expect(screen.getByText('OK')).toBeInTheDocument()
    expect(screen.getByText(/confirmado/)).toBeInTheDocument()
  })

  it('renders the insufficient-data badge, never a fabricated P̂, for INSUFFICIENT_DATA', async () => {
    global.fetch = _mockFetch({
      '/api/research/live/scenarios': {
        body: {
          context: FRESH_CONTEXT,
          scenarios: [
            {
              cell_key: 'below_prior_val__thin',
              filters: { opening_context: 'BELOW_PRIOR_VAL' },
              n: 3,
              p_hat: null,
              ci: { low: null, high: null, method: null },
              status: 'INSUFFICIENT_DATA',
              confirmation: 'confirmation-pending',
              study_id: 'B',
              study_version: 'v1',
              data_range: '2025-01-01_2026-06-30',
              book_id: 'B__2025-01-01_2026-06-30__abcd1234',
            },
          ],
          disclaimer: 'read-only research tool',
        },
      },
    })

    render(<ScenarioBoard />)

    expect(await screen.findByText('Datos insuficientes')).toBeInTheDocument()
    expect(screen.getByText('DATOS INSUFICIENTES')).toBeInTheDocument()
    // Never a fabricated precision number where P̂ would have rendered.
    expect(screen.queryByText(/^\d+,\d%$/)).not.toBeInTheDocument()
  })

  it('renders the stale badge instead of a guessed live classification', async () => {
    global.fetch = _mockFetch({
      '/api/research/live/scenarios': {
        body: { context: STALE_CONTEXT, scenarios: [], disclaimer: 'read-only research tool' },
      },
    })

    render(<ScenarioBoard />)

    expect(await screen.findByTestId('live-context-stale-badge')).toHaveTextContent('STALE')
    expect(screen.getByText(/registry snapshot is stale/)).toBeInTheDocument()
    expect(screen.getByTestId('scenario-board-empty')).toHaveTextContent(/contexto en vivo está degradado/)
  })

  // spe-dynamic-conditional-probabilities
  it('renders BOTH the base P̂ and the updated conditional P̂ with the active-precondition badge', async () => {
    global.fetch = _mockFetch({
      '/api/research/live/scenarios': {
        body: {
          context: { ...FRESH_CONTEXT, on_precondition: null, va_precondition: 'onl_first' },
          scenarios: [
            {
              cell_key: 'above_prior_vah__volume_z_high',
              filters: { opening_context: 'ABOVE_PRIOR_VAH', volume_z_bucket: 'high' },
              n: 120,
              p_hat: 0.936,
              ci: { low: 0.89, high: 0.97, method: 'wilson' },
              status: 'OK',
              confirmation: 'confirmed',
              conditional: [
                {
                  cell_key: 'va|onl_first::break_vah',
                  precondition: 'onl_first',
                  outcome_key: 'break_vah',
                  n: 80,
                  p_hat: 0.5,
                  ci: { low: 0.39, high: 0.61, method: 'wilson' },
                  status: 'OK',
                },
              ],
              study_id: 'B',
              study_version: 'v1',
              data_range: '2025-01-01_2026-06-30',
              book_id: 'B__2025-01-01_2026-06-30__abcd1234',
            },
          ],
          disclaimer: 'read-only research tool',
        },
      },
    })

    render(<ScenarioBoard />)

    // Base P̂ still renders (never overwritten by the conditional value) —
    // once as the headline number, once again inline in "Base: X% → ...".
    expect((await screen.findAllByText('93,6%')).length).toBeGreaterThanOrEqual(1)
    // Updated conditional P̂ renders alongside it.
    expect(screen.getByText(/50,0%/)).toBeInTheDocument()
    expect(screen.getByText(/Dado que ya tocó ONL/)).toBeInTheDocument()
    // Active-precondition badge.
    expect(screen.getByTestId('precondition-badge')).toHaveTextContent('ONL YA TOCADO')
    expect(screen.getByTestId(`conditional-shift-${'va|onl_first::break_vah'}`)).toBeInTheDocument()
  })

  it('renders the InsufficientDataBadge for the conditional part while keeping the base P̂', async () => {
    global.fetch = _mockFetch({
      '/api/research/live/scenarios': {
        body: {
          context: { ...FRESH_CONTEXT, on_precondition: null, va_precondition: 'vah_first' },
          scenarios: [
            {
              cell_key: 'above_prior_vah__volume_z_high',
              filters: { opening_context: 'ABOVE_PRIOR_VAH', volume_z_bucket: 'high' },
              n: 120,
              p_hat: 0.936,
              ci: { low: 0.89, high: 0.97, method: 'wilson' },
              status: 'OK',
              confirmation: 'confirmed',
              conditional: [
                {
                  cell_key: 'va|vah_first::break_val',
                  precondition: 'vah_first',
                  outcome_key: 'break_val',
                  n: 4,
                  p_hat: null,
                  ci: { low: null, high: null, method: null },
                  status: 'INSUFFICIENT_DATA',
                },
              ],
              study_id: 'B',
              study_version: 'v1',
              data_range: '2025-01-01_2026-06-30',
              book_id: 'B__2025-01-01_2026-06-30__abcd1234',
            },
          ],
          disclaimer: 'read-only research tool',
        },
      },
    })

    render(<ScenarioBoard />)

    // Base P̂ is untouched (headline number + inline "Base: X%" reference).
    expect((await screen.findAllByText('93,6%')).length).toBeGreaterThanOrEqual(1)
    // Conditional half degrades honestly instead of a fabricated P̂ —
    // the InsufficientDataBadge renders inside the conditional shift block.
    expect(screen.getByTestId(`conditional-shift-${'va|vah_first::break_val'}`)).toHaveTextContent(
      'Datos insuficientes',
    )
    expect(screen.getByTestId('precondition-badge')).toHaveTextContent('VAH YA ROTO')
  })

  it('renders base P̂ only when no conditional block is present (backward-compatible)', async () => {
    global.fetch = _mockFetch({
      '/api/research/live/scenarios': {
        body: {
          context: FRESH_CONTEXT,
          scenarios: [
            {
              cell_key: 'above_prior_vah__volume_z_high',
              filters: { opening_context: 'ABOVE_PRIOR_VAH', volume_z_bucket: 'high' },
              n: 120,
              p_hat: 0.62,
              ci: { low: 0.55, high: 0.68, method: 'wilson' },
              status: 'OK',
              confirmation: 'confirmed',
              study_id: 'B',
              study_version: 'v1',
              data_range: '2025-01-01_2026-06-30',
              book_id: 'B__2025-01-01_2026-06-30__abcd1234',
            },
          ],
          disclaimer: 'read-only research tool',
        },
      },
    })

    render(<ScenarioBoard />)

    expect(await screen.findByText('62,0%')).toBeInTheDocument()
    expect(screen.queryByTestId('precondition-badge')).not.toBeInTheDocument()
    expect(screen.queryByText(/Dado que/)).not.toBeInTheDocument()
  })
})
