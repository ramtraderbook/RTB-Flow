/**
 * Tests for VolumeProfileTable — NaN guard fix (FIX 3).
 *
 * fmtPrice must render the sentinel ('—') for NaN/null/undefined values
 * instead of the literal string "$NaN" / "NaN".
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import VolumeProfileTable from './VolumeProfileTable'
import useStore from '../hooks/useStore'

describe('VolumeProfileTable — NaN guard (FIX 3)', () => {
  it('renders the sentinel "—" instead of "NaN" when a VP level value is NaN', () => {
    useStore.setState({
      indicators: {
        general: {
          vpoc_4h: NaN,
          vah_4h: NaN,
          val_4h: NaN,
        },
      },
    })

    render(<VolumeProfileTable />)

    // No literal "NaN" text anywhere in the rendered output.
    expect(screen.queryByText(/NaN/)).toBeNull()
  })

  it('renders the sentinel for naked_vpoc_nearest.distance_usd when NaN', () => {
    useStore.setState({
      indicators: {
        general: {
          naked_vpoc_nearest: { price: 95000, timeframe: '4h', distance_usd: NaN, age_days: 2 },
        },
      },
    })

    render(<VolumeProfileTable />)

    expect(screen.queryByText(/NaN/)).toBeNull()
  })
})
