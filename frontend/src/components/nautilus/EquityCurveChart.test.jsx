import { describe, it, expect, vi } from 'vitest'
import { render, fireEvent } from '@testing-library/react'
import EquityCurveChart from './EquityCurveChart'

describe('EquityCurveChart chrome', () => {
  it('uses Neural reference and crosshair lines without changing the equity series', () => {
    const { container } = render(<EquityCurveChart equity={[100, 90]} />)
    const svg = container.querySelector('svg')
    const baseline = svg.querySelector('line[stroke-dasharray="4 3"]')
    expect(baseline).toHaveAttribute('stroke', 'var(--color-border-strong)')
    expect(svg.querySelector('path[stroke="var(--color-negative)"]')).toBeInTheDocument()
    vi.spyOn(svg, 'getBoundingClientRect').mockReturnValue({ left: 0, width: 800 })
    fireEvent.mouseMove(svg, { clientX: 60 })
    expect(svg.querySelector('line[stroke-dasharray="2 2"]')).toHaveAttribute('stroke', 'var(--color-border-strong)')
    expect(svg.querySelector('circle')).toHaveAttribute('fill', 'var(--color-negative)')
  })
})
