import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import Sparkline from './Sparkline'

describe('Sparkline colors', () => {
  it('uses the Neural border for the empty placeholder', () => {
    const { container } = render(<Sparkline data={[]} />)
    expect(container.querySelector('line')).toHaveAttribute('stroke', 'var(--color-border-strong)')
  })

  it('preserves rising, falling, flat and explicit data colors', () => {
    const { container, rerender } = render(<Sparkline data={[1, 2]} />)
    expect(container.querySelector('polyline')).toHaveAttribute('stroke', '#22c55e')
    rerender(<Sparkline data={[2, 1]} />)
    expect(container.querySelector('polyline')).toHaveAttribute('stroke', '#ef4444')
    rerender(<Sparkline data={[1, 1]} />)
    // L8: flat data remains neutral, but is readable on the Neural panel.
    expect(container.querySelector('polyline')).toHaveAttribute('stroke', '#94a3b8')
    rerender(<Sparkline data={[1, 2]} color="#123456" />)
    expect(container.querySelector('polyline')).toHaveAttribute('stroke', '#123456')
  })
})
