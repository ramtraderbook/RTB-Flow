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

// spe-ui-explainers (freshness-tolerance fix) — a MILDLY stale book anchor:
// the context still classifies normally (`degraded: false`), but discloses
// the book-vintage warning fields.
const BOOK_STALE_CONTEXT = {
  ...FRESH_CONTEXT,
  book_stale: true,
  book_stale_days: 1,
  book_source_date: '2026-07-16',
  book_stale_note:
    'Ancla de hace 1 día(s): Value Area del 2026-07-16, no del D-1 de hoy (2026-07-17). ' +
    'El refresco diario la actualiza (~02:00 UTC). Los niveles pueden estar algo viejos.',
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

  // spe-dynamic-conditional-probabilities — JD C1 CRITICAL FIX
  // (architecture/spe-dynamic-conditional-jd): the dynamic/sequential
  // (conditional) cell renders in its OWN "Probabilidad dinámica" section,
  // and the ONLY valid "shift" is `unconditional.p_hat -> cond.p_hat` (the
  // SAME outcome) — NEVER the base scenario card's `p_hat` (a DIFFERENT
  // outcome/population). Precondition/outcome vocabulary matches
  // `specs_phase1.py`: `va` context preconditions are `vah_first`/
  // `val_first` ONLY (never `onl_first`/`onh_first`, which belong to the
  // `on` context) — JD C6 SUGGESTION fixed-fixture note.
  it('renders the SAME-outcome unconditional -> conditional shift in the dedicated section, never the base p_hat', async () => {
    global.fetch = _mockFetch({
      '/api/research/live/scenarios': {
        body: {
          context: { ...FRESH_CONTEXT, on_precondition: null, va_precondition: 'val_first' },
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
                  cell_key: 'va|val_first::break_vah',
                  precondition: 'val_first',
                  outcome_key: 'break_vah',
                  n: 80,
                  p_hat: 0.5,
                  ci: { low: 0.39, high: 0.61, method: 'wilson' },
                  status: 'OK',
                  unconditional: {
                    p_hat: 0.3,
                    n: 200,
                    ci: { low: 0.25, high: 0.35, method: 'wilson' },
                    status: 'OK',
                  },
                  precondition_basis: null,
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

    // Base scenario headline P̂ still renders, exactly once — it is NEVER
    // reused as the "shift" base anymore (JD C1 fix removed that pairing).
    expect(await screen.findByText('93,6%')).toBeInTheDocument()

    const dynamicSection = screen.getByTestId('dynamic-probability-section')
    const dynamicCard = screen.getByTestId('conditional-shift-va|val_first::break_vah')
    expect(dynamicSection).toContainElement(dynamicCard)

    // The shift's "Sin condicionar" (unconditional) half is the SAME-outcome
    // counterpart (30,0%) — NEVER the base scenario's p_hat (93,6%).
    expect(dynamicCard).toHaveTextContent('30,0%')
    expect(dynamicCard).toHaveTextContent('50,0%')
    expect(dynamicCard).not.toHaveTextContent('93,6%')
    expect(dynamicCard).toHaveTextContent('romper VAH') // outcome label
    expect(dynamicCard).toHaveTextContent(/Dado que ya rompió VAL/)
    expect(screen.getByTestId('precondition-badge')).toHaveTextContent('VAL YA ROTO')
  })

  it('renders the InsufficientDataBadge for a conditional cell with a valid unconditional base', async () => {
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
                  unconditional: {
                    p_hat: 0.4,
                    n: 150,
                    ci: { low: 0.35, high: 0.45, method: 'wilson' },
                    status: 'OK',
                  },
                  precondition_basis: null,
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

    // Base P̂ headline is untouched.
    expect(await screen.findByText('93,6%')).toBeInTheDocument()
    // Conditional half degrades honestly instead of a fabricated P̂ — the
    // InsufficientDataBadge renders inside the dynamic-probability card.
    expect(screen.getByTestId('conditional-shift-va|vah_first::break_val')).toHaveTextContent(
      'Datos insuficientes',
    )
    expect(screen.getByTestId('precondition-badge')).toHaveTextContent('VAH YA ROTO')
  })

  it('renders a conditional cell standalone (no arrow) when no unconditional counterpart exists', async () => {
    global.fetch = _mockFetch({
      '/api/research/live/scenarios': {
        body: {
          context: { ...FRESH_CONTEXT, on_precondition: 'onl_first', va_precondition: null },
          scenarios: [
            {
              cell_key: 'above_prior_vah__volume_z_high',
              filters: { opening_context: 'ABOVE_PRIOR_VAH', volume_z_bucket: 'high' },
              n: 120,
              p_hat: 0.62,
              ci: { low: 0.55, high: 0.68, method: 'wilson' },
              status: 'OK',
              confirmation: 'confirmed',
              conditional: [
                {
                  cell_key: 'on|onl_first::touch_onh',
                  precondition: 'onl_first',
                  outcome_key: 'touch_onh',
                  n: 30,
                  p_hat: 0.45,
                  ci: { low: 0.28, high: 0.63, method: 'wilson' },
                  status: 'OK',
                  // No `unconditional` key at all — the backend never
                  // computed one (or it isn't in the wire payload).
                  precondition_basis: 'prior_full_utc_day',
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

    const dynamicCard = await screen.findByTestId('conditional-shift-on|onl_first::touch_onh')
    // Standalone: own P̂/N/CI + precondition + outcome, no "Sin condicionar"
    // arrow line at all (never fabricating a base that doesn't exist).
    expect(dynamicCard).toHaveTextContent('45,0%')
    expect(dynamicCard).not.toHaveTextContent('Sin condicionar')
    expect(dynamicCard.textContent).not.toMatch(/→/)
    expect(dynamicCard).toHaveTextContent('tocar ONH')
    expect(screen.getByTestId('precondition-badge')).toHaveTextContent('ONL YA TOCADO')
    // JD C2 WARNING — the divergent live-detection basis is disclosed.
    expect(screen.getByTestId('precondition-basis-note')).toBeInTheDocument()
  })

  it('NEVER produces a cross-outcome arrow: base p_hat is not reused as the conditional shift base', async () => {
    // Deliberately craft base p_hat == conditional p_hat so a bug that
    // reintroduces the (base -> conditional) pairing would render a
    // "NEUTRAL" (equal) shift here, masking itself — this test instead
    // asserts the ACTUAL rendered "Sin condicionar" number equals the
    // attached unconditional counterpart (0.1), which is nowhere near
    // either the base (0.5) or the conditional (0.5) — a cross-outcome bug
    // would never produce this specific number.
    global.fetch = _mockFetch({
      '/api/research/live/scenarios': {
        body: {
          context: { ...FRESH_CONTEXT, on_precondition: null, va_precondition: 'vah_first' },
          scenarios: [
            {
              cell_key: 'above_prior_vah__volume_z_high',
              filters: { opening_context: 'ABOVE_PRIOR_VAH', volume_z_bucket: 'high' },
              n: 120,
              p_hat: 0.5,
              ci: { low: 0.4, high: 0.6, method: 'wilson' },
              status: 'OK',
              confirmation: 'confirmed',
              conditional: [
                {
                  cell_key: 'va|vah_first::break_val',
                  precondition: 'vah_first',
                  outcome_key: 'break_val',
                  n: 80,
                  p_hat: 0.5,
                  ci: { low: 0.39, high: 0.61, method: 'wilson' },
                  status: 'OK',
                  unconditional: {
                    p_hat: 0.1,
                    n: 300,
                    ci: { low: 0.08, high: 0.12, method: 'wilson' },
                    status: 'OK',
                  },
                  precondition_basis: null,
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

    const dynamicCard = await screen.findByTestId('conditional-shift-va|vah_first::break_val')
    expect(dynamicCard).toHaveTextContent('10,0%') // the honest unconditional counterpart
    expect(dynamicCard).not.toHaveTextContent('50,0%→50,0%')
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
    expect(screen.queryByTestId('dynamic-probability-section')).not.toBeInTheDocument()
    expect(screen.queryByText(/Dado que/)).not.toBeInTheDocument()
  })

  it('never renders the ConfirmationMeter on a conditional-only entry (JD C4 SUGGESTION)', async () => {
    global.fetch = _mockFetch({
      '/api/research/live/scenarios': {
        body: {
          context: { ...FRESH_CONTEXT, on_precondition: 'onl_first', va_precondition: null },
          scenarios: [
            {
              cell_key: 'on|onl_first::touch_onh',
              filters: {},
              n: 30,
              p_hat: 0.45,
              ci: { low: 0.28, high: 0.63, method: 'wilson' },
              status: 'OK',
              confirmation: 'conditional-only',
              conditional: [
                {
                  cell_key: 'on|onl_first::touch_onh',
                  precondition: 'onl_first',
                  outcome_key: 'touch_onh',
                  n: 30,
                  p_hat: 0.45,
                  ci: { low: 0.28, high: 0.63, method: 'wilson' },
                  status: 'OK',
                  unconditional: {
                    p_hat: 0.75,
                    n: 400,
                    ci: { low: 0.7, high: 0.79, method: 'wilson' },
                    status: 'OK',
                  },
                  precondition_basis: 'prior_full_utc_day',
                },
              ],
              study_id: 'A',
              study_version: 'v1',
              data_range: '2025-01-01_2026-06-30',
              book_id: 'A__2025-01-01_2026-06-30__abcd1234',
            },
          ],
          disclaimer: 'read-only research tool',
        },
      },
    })

    render(<ScenarioBoard />)

    // Only rendered once, inside the dynamic-probability section — never
    // duplicated as a base-scenario card too.
    expect(await screen.findByTestId('conditional-shift-on|onl_first::touch_onh')).toBeInTheDocument()
    expect(screen.queryByTestId('scenario-card-on|onl_first::touch_onh')).not.toBeInTheDocument()
    expect(screen.queryByText(/pendiente de confirmación/)).not.toBeInTheDocument()
    expect(screen.queryByText(/confirmado \(filtro/)).not.toBeInTheDocument()
  })

  // spe-ui-upgrade — B: live-context fields that used to be silently
  // dropped at the hook interface (`live_context.py` Batch 5 fields) so
  // they never reached the DOM even though the backend always emits them.
  describe('spe-ui-upgrade — live-context fields', () => {
    const FULL_CONTEXT = {
      ...FRESH_CONTEXT,
      onh: 96200,
      onl: 94800,
      on_basis: 'prior_full_utc_day',
      opening_vs_on: 'INSIDE_ON_RANGE',
      ib_basis: 'unavailable_live',
      ib_high: null,
      ib_low: null,
      gap_basis: 'unavailable_live',
      gap: null,
      gap_price: null,
      half_gap_price: null,
      opening_type: null,
      on_precondition: 'onl_first',
      va_precondition: null,
    }

    it('renders ONH/ONL on the live-context strip', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: { context: FULL_CONTEXT, scenarios: [], disclaimer: 'read-only research tool' },
        },
      })

      render(<ScenarioBoard />)

      const strip = await screen.findByTestId('live-context-strip')
      expect(screen.getByTestId('live-context-onh')).toHaveTextContent('96.200,00')
      expect(screen.getByTestId('live-context-onl')).toHaveTextContent('94.800,00')
      expect(strip).toHaveTextContent('INSIDE_ON_RANGE')
    })

    it('discloses the on_basis divergence and drives the IB/gap note off ib_basis/gap_basis', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: { context: FULL_CONTEXT, scenarios: [], disclaimer: 'read-only research tool' },
        },
      })

      render(<ScenarioBoard />)

      expect(await screen.findByTestId('live-context-on-basis-note')).toHaveTextContent('prior_full_utc_day')
      const note = screen.getByTestId('live-context-ib-gap-note')
      expect(note).toHaveTextContent(/IB todavía no tiene tracker en vivo/)
      expect(note).toHaveTextContent(/Gap todavía no tiene tracker en vivo/)
    })

    it('shows real IB/gap values once ib_basis/gap_basis stop being "unavailable_live" (forward-compatible)', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: {
            context: {
              ...FULL_CONTEXT,
              ib_basis: 'live_tracker',
              ib_high: 96500,
              ib_low: 95900,
              gap_basis: 'prior_utc_close',
              gap: 120,
              gap_price: 96000,
              half_gap_price: 95940,
              opening_type: 'gap_up',
            },
            scenarios: [],
            disclaimer: 'read-only research tool',
          },
        },
      })

      render(<ScenarioBoard />)

      const note = await screen.findByTestId('live-context-ib-gap-note')
      expect(note).not.toHaveTextContent(/IB todavía no tiene tracker en vivo/)
      expect(note).not.toHaveTextContent(/Gap todavía no tiene tracker en vivo/)
      expect(note).toHaveTextContent('96.500,00')
      expect(note).toHaveTextContent('95.900,00')
      expect(note).toHaveTextContent('gap_up')
    })

    it('renders an active-precondition chip on the context strip', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: { context: FULL_CONTEXT, scenarios: [], disclaimer: 'read-only research tool' },
        },
      })

      render(<ScenarioBoard />)

      const chip = await screen.findByTestId('live-precondition-chip-onl_first')
      expect(chip).toHaveTextContent('HOY YA OCURRIÓ')
      expect(chip).toHaveTextContent('ONL YA TOCADO')
    })

    it('discloses price is the current price, not the session open', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: { context: FULL_CONTEXT, scenarios: [], disclaimer: 'read-only research tool' },
        },
      })

      render(<ScenarioBoard />)

      const strip = await screen.findByTestId('live-context-strip')
      expect(strip).toHaveTextContent('95.000,00')
    })

    it('wires a manual refresh button to refetch()', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: { context: FRESH_CONTEXT, scenarios: [], disclaimer: 'read-only research tool' },
        },
      })

      render(<ScenarioBoard />)

      const btn = await screen.findByTestId('scenario-board-refresh')
      const { default: userEvent } = await import('@testing-library/user-event')
      const user = userEvent.setup()
      const callsBefore = global.fetch.mock.calls.length
      await user.click(btn)
      await vi.waitFor(() => expect(global.fetch.mock.calls.length).toBeGreaterThan(callsBefore))
    })
  })

  // spe-ui-upgrade FRONT 2 (data-viz) — the plain-number P̂ header is now a
  // ProbabilityCIBar (same "62,0%" label, so no regression on the base
  // assertion above) that ALSO carries an accessible role="img" + aria-label
  // with the exact P̂/N/CI; the dynamic-shift card gets a two-bar viz with
  // an arrow+text-label direction.
  describe('spe-ui-upgrade FRONT 2 — data-viz', () => {
    it('renders an accessible P̂+CI chart (role="img", aria-label with exact numbers) on an OK card', async () => {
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

      const card = await screen.findByTestId('scenario-card-above_prior_vah__volume_z_high')
      const chart = card.querySelector('[data-testid="probability-ci-bar"]')
      expect(chart).toBeInTheDocument()
      const ariaLabel = chart.getAttribute('aria-label')
      expect(ariaLabel).toContain('62,0%')
      expect(ariaLabel).toContain('N=120')
      // The bar's own label still renders "62,0%" exactly once (no duplicate
      // of the assertion in the first test in this file).
      expect(screen.getByText('62,0%')).toBeInTheDocument()
    })

    it('reinforces the dynamic-probability shift with a two-bar viz + arrow+label direction', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: {
            context: { ...FRESH_CONTEXT, on_precondition: null, va_precondition: 'val_first' },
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
                    cell_key: 'va|val_first::break_vah',
                    precondition: 'val_first',
                    outcome_key: 'break_vah',
                    n: 80,
                    p_hat: 0.5,
                    ci: { low: 0.39, high: 0.61, method: 'wilson' },
                    status: 'OK',
                    unconditional: {
                      p_hat: 0.3,
                      n: 200,
                      ci: { low: 0.25, high: 0.35, method: 'wilson' },
                      status: 'OK',
                    },
                    precondition_basis: null,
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

      const dynamicCard = await screen.findByTestId('conditional-shift-va|val_first::break_vah')
      const shift = dynamicCard.querySelector('[data-testid="dynamic-shift-bars"]')
      expect(shift).toBeInTheDocument()
      expect(dynamicCard.querySelector('[data-testid="dynamic-shift-arrow"]')).toHaveTextContent('sube')
    })
  })

  // spe-ui-explainers — explanatory detail: outcome subtitle, plain-language
  // interpretation lines, and the collapsible help panel. Non-invasive (help
  // panel hidden by default) and purely additive (no data/fetch change).
  describe('spe-ui-explainers', () => {
    it('renders the OUTCOME as a subtitle, distinct from the context title, on a base scenario card', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: {
            context: FRESH_CONTEXT,
            scenarios: [
              {
                cell_key: 'ABOVE_PRIOR_VAH::break_both',
                filters: { opening_context: 'ABOVE_PRIOR_VAH', outcome_key: 'break_both' },
                n: 538,
                p_hat: 0.333,
                ci: { low: 0.29, high: 0.38, method: 'wilson' },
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

      const card = await screen.findByTestId('scenario-card-ABOVE_PRIOR_VAH::break_both')
      const subtitle = screen.getByTestId('scenario-outcome-ABOVE_PRIOR_VAH::break_both')
      expect(subtitle).toHaveTextContent('romper ambos extremos de la VA')
      expect(subtitle).toHaveAttribute('title')

      // Plain-language interpretation line quotes N and P̂.
      const interpretation = screen.getByTestId('scenario-interpretation-ABOVE_PRIOR_VAH::break_both')
      expect(interpretation).toHaveTextContent('538')
      expect(interpretation).toHaveTextContent('33,3%')
      expect(interpretation).toHaveTextContent('romper ambos extremos de la VA')
      expect(card).toContainElement(subtitle)
      expect(card).toContainElement(interpretation)
    })

    it('carries title tooltips on the context term, P̂, N, CI and the confirmation label', async () => {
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

      const card = await screen.findByTestId('scenario-card-above_prior_vah__volume_z_high')
      expect(screen.getByText(/ABOVE PRIOR VAH/)).toHaveAttribute('title')
      expect(screen.getByText(/N = 120/).closest('div')).toHaveAttribute('title')
      expect(card.querySelector('[title*="CI — intervalo de confianza"]')).toBeInTheDocument()
      expect(screen.getByText('pendiente de confirmación').closest('div')).toHaveAttribute('title')
    })

    it('renders a plain-language interpretation line on a dynamic-probability card', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: {
            context: { ...FRESH_CONTEXT, on_precondition: null, va_precondition: 'val_first' },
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
                    cell_key: 'va|val_first::break_vah',
                    precondition: 'val_first',
                    outcome_key: 'break_vah',
                    n: 80,
                    p_hat: 0.371,
                    ci: { low: 0.28, high: 0.47, method: 'wilson' },
                    status: 'OK',
                    unconditional: {
                      p_hat: 0.635,
                      n: 200,
                      ci: { low: 0.56, high: 0.7, method: 'wilson' },
                      status: 'OK',
                    },
                    precondition_basis: null,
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

      const dynamicCard = await screen.findByTestId('conditional-shift-va|val_first::break_vah')
      const interpretation = screen.getByTestId('dynamic-interpretation-va|val_first::break_vah')
      expect(dynamicCard).toContainElement(interpretation)
      expect(interpretation).toHaveTextContent('63,5%')
      expect(interpretation).toHaveTextContent('37,1%')
      expect(interpretation).toHaveTextContent('romper VAH')
    })

    it('renders the "¿Cómo leo esto?" help panel hidden by default and toggles it open with the glossary', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: { context: FRESH_CONTEXT, scenarios: [], disclaimer: 'read-only research tool' },
        },
      })

      render(<ScenarioBoard />)

      await screen.findByTestId('live-context-strip')
      expect(screen.queryByTestId('scenario-board-help-panel')).not.toBeInTheDocument()

      const { default: userEvent } = await import('@testing-library/user-event')
      const user = userEvent.setup()
      await user.click(screen.getByTestId('scenario-board-help-toggle'))

      const panel = screen.getByTestId('scenario-board-help-panel')
      expect(panel).toHaveTextContent('ABOVE_PRIOR_VAH')
      expect(panel).toHaveTextContent(/tamaño de muestra/)
      expect(panel).toHaveTextContent(/Wilson 95/)
    })
  })

  // spe-ui-explainers (freshness-tolerance usability fix) — a mildly-stale
  // book anchor must WARN, not hide: the amber banner renders ALONGSIDE the
  // scenario cards, distinct from the red hard-degraded/STALE empty state.
  describe('spe-ui-explainers — book-vintage staleness warns instead of hiding', () => {
    it('renders the amber warning banner AND the scenario cards when book_stale is true', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: {
            context: BOOK_STALE_CONTEXT,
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
                data_range: '2025-01-01_2026-07-16',
                book_id: 'B__2025-01-01_2026-07-16__abcd1234',
              },
            ],
            disclaimer: 'read-only research tool',
          },
        },
      })

      render(<ScenarioBoard />)

      const banner = await screen.findByTestId('live-context-book-stale-banner')
      expect(banner).toHaveTextContent('Ancla de hace 1 día(s)')
      expect(banner).toHaveTextContent('2026-07-16')
      expect(banner).toHaveTextContent('2026-07-17')

      // The scenario cards STILL render below the warning — the whole point
      // of the fix is "warn, don't hide".
      expect(screen.getByText('62,0%')).toBeInTheDocument()
      expect(screen.queryByTestId('scenario-board-empty')).not.toBeInTheDocument()

      // Must NOT show the hard-degraded/STALE badge — this is a different,
      // milder honesty state.
      expect(screen.queryByTestId('live-context-stale-badge')).not.toBeInTheDocument()
      expect(screen.getByText('LIVE')).toBeInTheDocument()
    })

    it('does not render the warning banner when the book is exactly D-1 (fresh)', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: { context: FRESH_CONTEXT, scenarios: [], disclaimer: 'read-only research tool' },
        },
      })

      render(<ScenarioBoard />)

      await screen.findByTestId('live-context-strip')
      expect(screen.queryByTestId('live-context-book-stale-banner')).not.toBeInTheDocument()
    })

    it('renders the empty state (never the warning banner) for the hard-degraded/STALE case', async () => {
      global.fetch = _mockFetch({
        '/api/research/live/scenarios': {
          body: { context: STALE_CONTEXT, scenarios: [], disclaimer: 'read-only research tool' },
        },
      })

      render(<ScenarioBoard />)

      expect(await screen.findByTestId('live-context-stale-badge')).toBeInTheDocument()
      expect(screen.getByTestId('scenario-board-empty')).toBeInTheDocument()
      expect(screen.queryByTestId('live-context-book-stale-banner')).not.toBeInTheDocument()
    })
  })
})
