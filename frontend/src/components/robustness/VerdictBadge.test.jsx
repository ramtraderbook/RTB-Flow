import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import VerdictBadge from './VerdictBadge'

describe('VerdictBadge', () => {
  it('dsr=0.7, pbo=0.4 -> renders ROBUST', () => {
    render(<VerdictBadge dsr={0.7} pbo={0.4} />)
    expect(screen.getByText('ROBUST')).toBeInTheDocument()
    expect(screen.getByText(/estimación local/i)).toBeInTheDocument()
  })

  it('dsr=0.5 -> renders REJECT (H4, judgment-day R2: DSR is the sole client-side gate; dsr<=DSR_MIN fails it regardless of pbo, which is now a display-only single-config diagnostic and never affects the verdict)', () => {
    render(<VerdictBadge dsr={0.5} pbo={0.4} />)
    expect(screen.getByText('REJECT')).toBeInTheDocument()
    expect(screen.getByText(/estimación local/i)).toBeInTheDocument()
  })

  it('dsr=0.6, pbo=0.5 (boundary) -> renders REJECT', () => {
    render(<VerdictBadge dsr={0.6} pbo={0.5} />)
    expect(screen.getByText('REJECT')).toBeInTheDocument()
    expect(screen.getByText(/estimación local/i)).toBeInTheDocument()
  })

  it('dsr=null, pbo=0.4 -> renders INSUFFICIENT (C2, judgment-day round 2 — insufficient data is not a failed test)', () => {
    render(<VerdictBadge dsr={null} pbo={0.4} />)
    expect(screen.getByText('INSUFFICIENT')).toBeInTheDocument()
    expect(screen.queryByText('REJECT')).not.toBeInTheDocument()
    expect(screen.getByText(/estimación local/i)).toBeInTheDocument()
  })

  it('dsr=null, pbo=null -> renders INSUFFICIENT with a neutral (non-red) label', () => {
    render(<VerdictBadge dsr={null} pbo={null} />)
    expect(screen.getByText('INSUFFICIENT')).toBeInTheDocument()
    expect(screen.getByText(/datos insuficientes/i)).toBeInTheDocument()
  })
})
