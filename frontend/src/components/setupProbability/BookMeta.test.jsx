/**
 * BookMeta.test.jsx — spe-ui-upgrade coverage for fields the UI used to
 * silently drop even though the backend already computes/persists them:
 * `global_notes` (load-bearing honesty callout), `live_prior_day_vp`
 * (finalized D-1 VA anchor), `calendar_config` (mining window), and
 * `feature_hash` alongside `code_hash`. Also covers the manual refresh
 * button (`onRefresh`).
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import BookMeta from './BookMeta'

const BOOK = {
  study_id: 'B',
  study_version: 'v1',
  data_range: '2020-01-01_2026-07-17',
  built_at: '2026-07-17T00:00:00Z',
  code_hash: 'd165e80b1234',
  feature_hash: '0f2778cb17bb64fb',
  symbol: 'BTCUSDT',
  min_n: 50,
  global_notes: [
    'data source: klines_1m (PRIMARY spine) — prior-day VAH/VAL/VPOC is an APPROXIMATION of the ' +
      'tick-exact Cribado VP; order-flow confirmation is UNAVAILABLE in this mode.',
    '1/2390 day(s) skipped (INSUFFICIENT_DATA coverage): 2020-01-01',
  ],
  calendar_config: { gap_min_bps: 5.0, gap_reference: 'prior_utc_close', ib_minutes: 60, overnight_minutes: 480 },
  live_prior_day_vp: { source_date: '2026-07-17', vah: 63680.0, val: 62710.0, vpoc: 62810.0 },
}

describe('BookMeta — spe-ui-upgrade', () => {
  it('renders global_notes as a visible honesty callout', () => {
    render(<BookMeta book={BOOK} />)

    const notes = screen.getByTestId('book-meta-global-notes')
    expect(notes).toHaveTextContent(/APPROXIMATION of the tick-exact Cribado VP/)
    expect(notes).toHaveTextContent(/order-flow confirmation is UNAVAILABLE/)
    expect(notes).toHaveTextContent(/1\/2390 day\(s\) skipped/)
  })

  it('renders live_prior_day_vp (VAH/VAL/VPOC + source_date)', () => {
    render(<BookMeta book={BOOK} />)

    const vp = screen.getByTestId('book-meta-live-prior-day-vp')
    expect(vp).toHaveTextContent('63.680,00')
    expect(vp).toHaveTextContent('62.710,00')
    expect(vp).toHaveTextContent('62.810,00')
    expect(vp).toHaveTextContent('2026-07-17')
  })

  it('renders calendar_config as the mining-window parameters', () => {
    render(<BookMeta book={BOOK} />)

    const cfg = screen.getByTestId('book-meta-calendar-config')
    expect(cfg).toHaveTextContent('gap_min_bps=5')
    expect(cfg).toHaveTextContent('ib_minutes=60')
    expect(cfg).toHaveTextContent('overnight_minutes=480')
  })

  it('renders feature_hash alongside code_hash', () => {
    render(<BookMeta book={BOOK} />)

    const meta = screen.getByTestId('book-meta')
    expect(meta).toHaveTextContent('d165e80b')
    expect(meta).toHaveTextContent('0f2778cb')
  })

  it('does not render the notes/VP/calendar blocks when absent (backward-compatible)', () => {
    render(<BookMeta book={{ study_id: 'B', data_range: '2025-01-01_2025-02-01' }} />)

    expect(screen.queryByTestId('book-meta-global-notes')).not.toBeInTheDocument()
    expect(screen.queryByTestId('book-meta-live-prior-day-vp')).not.toBeInTheDocument()
    expect(screen.queryByTestId('book-meta-calendar-config')).not.toBeInTheDocument()
    expect(screen.getByTestId('book-meta')).toBeInTheDocument()
  })

  it('wires the manual refresh button to onRefresh when provided', async () => {
    const onRefresh = vi.fn()
    const user = userEvent.setup()
    render(<BookMeta book={BOOK} onRefresh={onRefresh} />)

    await user.click(screen.getByTestId('book-meta-refresh'))
    expect(onRefresh).toHaveBeenCalledTimes(1)
  })

  it('does not render a refresh button when onRefresh is not provided', () => {
    render(<BookMeta book={BOOK} />)
    expect(screen.queryByTestId('book-meta-refresh')).not.toBeInTheDocument()
  })
})
