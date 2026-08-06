import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import DetailsBlock from './DetailsBlock'

describe('DetailsBlock', () => {
  it('renders the empty label when details is null/undefined', () => {
    render(<DetailsBlock details={null} emptyLabel="Sin evidencia" />)
    expect(screen.getByText('Sin evidencia')).toBeInTheDocument()
  })

  it('renders numeric values in European format (dot thousands, comma decimals) — Judgment Day finding F', () => {
    render(<DetailsBlock details={{ duration_s: 12.4, num_bars: 500, total: 1234.56 }} />)
    expect(screen.getByText('12,4')).toBeInTheDocument()
    expect(screen.getByText('500')).toBeInTheDocument()
    expect(screen.getByText('1.234,56')).toBeInTheDocument()
    // Never the raw Anglo string form.
    expect(screen.queryByText('12.4')).not.toBeInTheDocument()
    expect(screen.queryByText('1234.56')).not.toBeInTheDocument()
  })

  it('renders string and null values unaffected by numeric formatting', () => {
    render(<DetailsBlock details={{ result_class: 'SCREENING', missing: null }} />)
    expect(screen.getByText('SCREENING')).toBeInTheDocument()
    expect(screen.getByText('—')).toBeInTheDocument()
  })

  it('redacts a smuggled oos_from/oos_to key and shows a visible warning', () => {
    render(<DetailsBlock details={{ oos_from: '2026-07-01', ok: true }} />)
    expect(screen.queryByText(/2026-07-01/)).not.toBeInTheDocument()
    expect(screen.getByText(/clave reservada de la ventana OOS/)).toBeInTheDocument()
  })

  it('Judgment Day round 2 finding A: a small nonzero value never renders as a zero-looking string', () => {
    render(<DetailsBlock details={{ dsr: 1e-7, age_days: 2.5e-7, other: 1.5e-7 }} />)
    // Old bug: (1e-7).toString() === '1e-7' has no '.' → 0 decimals → "0".
    expect(screen.queryByText('0')).not.toBeInTheDocument()
    // Old bug: (2.5e-7).toString() === '2.5e-7' → 4 decimals → "0,0000".
    expect(screen.queryByText('0,0000')).not.toBeInTheDocument()
    expect(screen.getByText('0,0000001')).toBeInTheDocument()
    expect(screen.getByText('0,00000025')).toBeInTheDocument()
    expect(screen.getByText('0,00000015')).toBeInTheDocument()
  })

  it('Judgment Day round 2 finding A: keeps ordinary formatting correct for a large value and -0', () => {
    render(<DetailsBlock details={{ big: 1_234_567, zero: -0 }} />)
    expect(screen.getByText('1.234.567')).toBeInTheDocument()
    // -0 is mathematically zero — must render as "0", never the confusing "-0".
    expect(screen.getByText('0')).toBeInTheDocument()
    expect(screen.queryByText('-0')).not.toBeInTheDocument()
  })
})
