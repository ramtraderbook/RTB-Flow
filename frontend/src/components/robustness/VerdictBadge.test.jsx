import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import VerdictBadge from './VerdictBadge'

describe('VerdictBadge', () => {
  it('dsr=0.7, pbo=0.4 -> renders ROBUST', () => {
    render(<VerdictBadge dsr={0.7} pbo={0.4} />)
    expect(screen.getByText('ROBUST')).toBeInTheDocument()
    expect(screen.getByText(/client-side/i)).toBeInTheDocument()
  })

  it('dsr=0.5, pbo=0.4 -> renders CAUTION', () => {
    render(<VerdictBadge dsr={0.5} pbo={0.4} />)
    expect(screen.getByText('CAUTION')).toBeInTheDocument()
    expect(screen.getByText(/client-side/i)).toBeInTheDocument()
  })

  it('dsr=0.6, pbo=0.5 (boundary) -> renders REJECT', () => {
    render(<VerdictBadge dsr={0.6} pbo={0.5} />)
    expect(screen.getByText('REJECT')).toBeInTheDocument()
    expect(screen.getByText(/client-side/i)).toBeInTheDocument()
  })

  it('dsr=null, pbo=0.4 -> renders REJECT', () => {
    render(<VerdictBadge dsr={null} pbo={0.4} />)
    expect(screen.getByText('REJECT')).toBeInTheDocument()
    expect(screen.getByText(/client-side/i)).toBeInTheDocument()
  })
})
