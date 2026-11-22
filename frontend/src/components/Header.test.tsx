import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Header from './Header'

describe('Header layout', () => {
  it('keeps the navigation scrollable independently of the market and controls', () => {
    render(<MemoryRouter><Header /></MemoryRouter>)
    const nav = screen.getByRole('navigation', { name: 'Principal' })
    expect(nav).toHaveClass('overflow-x-auto', 'min-w-0')
    expect(screen.getByRole('link', { name: 'CAMPAIGNS' })).toBeInTheDocument()
    expect(screen.getByText('BTCUSDT PERP').closest('[data-header-market]')).toHaveClass('shrink-0')
    expect(screen.getByText('RTB-Flow').parentElement).toHaveClass('shrink-0', 'whitespace-nowrap')
  })
})
