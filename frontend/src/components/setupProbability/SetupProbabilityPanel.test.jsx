/**
 * SetupProbabilityPanel.test.jsx — smoke test for the tab shell: tablist
 * a11y wiring, mounted-hidden tabpanels (survives a tab switch, mirrors
 * RobustnessPanel.test.jsx's convention), and the always-visible honesty
 * footer (HARD CONSTRAINT: SPE output must never read as live PnL/edge).
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import SetupProbabilityPanel from './SetupProbabilityPanel'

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

beforeEach(() => {
  localStorage.clear()
  vi.spyOn(globalThis, 'setInterval').mockImplementation(() => 999)
  global.fetch = _mockFetch({
    '/api/research/live/scenarios': {
      body: {
        context: { symbol: 'BTCUSDT', degraded: true, degraded_reason: 'no live price available yet' },
        scenarios: [],
        disclaimer: 'read-only research tool',
      },
    },
    '/api/research/studies': {
      body: {
        studies: [
          {
            id: 'B',
            family: 'value_area',
            version: 'v1',
            description: 'Prior-Day Value Area',
            min_n: 50,
            strata: [],
            required_features: [],
            lookback_policy: 'd_minus_1_finalized',
          },
        ],
        disclaimer: 'read-only research tool',
      },
    },
    '/api/research/books': { body: { books: [], disclaimer: 'read-only research tool' } },
    '/api/research/jobs': { body: [] },
  })
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('SetupProbabilityPanel', () => {
  it('renders the tablist and honesty footer, and switches tabs', async () => {
    const user = userEvent.setup()
    render(<SetupProbabilityPanel />)

    expect(screen.getByText('Setup Probability Engine')).toBeInTheDocument()

    const tablist = screen.getByRole('tablist', { name: /Setup Probability Engine/i })
    expect(tablist).toBeInTheDocument()

    const scenarioTab = screen.getByRole('tab', { name: 'Scenario Board' })
    const explorerTab = screen.getByRole('tab', { name: 'Study Explorer' })
    const buildTab = screen.getByRole('tab', { name: 'Books/Build' })
    expect(scenarioTab).toHaveAttribute('aria-selected', 'true')
    expect(explorerTab).toHaveAttribute('aria-selected', 'false')
    expect(buildTab).toHaveAttribute('aria-selected', 'false')

    // All three tabpanels stay MOUNTED (display:none), never unmounted.
    expect(screen.getByTestId('sp-tab-panel-scenarioBoard')).toBeVisible()
    expect(screen.getByTestId('sp-tab-panel-studyExplorer')).toHaveStyle({ display: 'none' })
    expect(screen.getByTestId('sp-tab-panel-booksBuild')).toHaveStyle({ display: 'none' })

    await user.click(buildTab)
    expect(buildTab).toHaveAttribute('aria-selected', 'true')
    expect(screen.getByTestId('sp-tab-panel-booksBuild')).toBeVisible()
    expect(screen.getByTestId('sp-tab-panel-scenarioBoard')).toHaveStyle({ display: 'none' })

    // spe-ui-upgrade — the footer now renders the server-provided
    // `disclaimer` (from `GET /api/research/studies`, already mocked above
    // as 'read-only research tool') instead of a hardcoded string.
    const footer = screen.getByTestId('sp-honesty-footer')
    expect(footer).toHaveTextContent('read-only research tool')
  })

  it('uses the chrome accent for the active tab when switching', async () => {
    render(<SetupProbabilityPanel />)
    const scenario = screen.getByRole('tab', { name: 'Scenario Board' })
    const explorer = screen.getByRole('tab', { name: 'Study Explorer' })
    expect(scenario.style.background).toBe('var(--color-primary)')
    expect(scenario.style.border).toContain('var(--color-primary)')
    await userEvent.click(explorer)
    expect(explorer.style.background).toBe('var(--color-primary)')
    expect(explorer.style.border).toContain('var(--color-primary)')
    expect(scenario.style.background).toBe('var(--color-panel-alt)')
  })

  it('falls back to the hardcoded Spanish disclaimer when the server does not provide one', async () => {
    global.fetch = _mockFetch({
      '/api/research/live/scenarios': {
        body: {
          context: { symbol: 'BTCUSDT', degraded: true, degraded_reason: 'no live price available yet' },
          scenarios: [],
        },
      },
      '/api/research/studies': { body: { studies: [] } }, // no `disclaimer` field
      '/api/research/books': { body: { books: [] } },
      '/api/research/jobs': { body: [] },
    })

    render(<SetupProbabilityPanel />)

    const footer = await screen.findByTestId('sp-honesty-footer')
    expect(footer).toHaveTextContent('Frecuencias empíricas sobre BTCUSDT histórico.')
    expect(footer).toHaveTextContent('No es edge en vivo.')
    expect(footer).toHaveTextContent('No es PnL de Cribado.')
    expect(footer).toHaveTextContent('No es consejo financiero.')
  })

  it('shows the actionable empty state naming the data scripts when a study has no book', async () => {
    render(<SetupProbabilityPanel />)

    const explorerTab = screen.getByRole('tab', { name: 'Study Explorer' })
    const user = userEvent.setup()
    await user.click(explorerTab)

    const empty = await screen.findByTestId('study-explorer-empty')
    expect(empty).toHaveTextContent('scripts/download_history.py')
    expect(empty).toHaveTextContent('scripts/build_cache_nautilus.py')
    expect(empty).toHaveTextContent('Books/Build')
  })
})
