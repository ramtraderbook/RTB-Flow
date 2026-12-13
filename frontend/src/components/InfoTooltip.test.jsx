import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import InfoTooltip from './InfoTooltip'

afterEach(cleanup)

describe('InfoTooltip chrome', () => {
  it('uses Neural tokens for the trigger and tooltip', () => {
    render(<InfoTooltip content="Tooltip content" />)
    const trigger = screen.getByRole('button', { name: 'More information' })
    expect(trigger.firstChild.style.borderBottom).toContain('var(--color-border-strong)')
    fireEvent.focus(trigger)
    const tooltip = screen.getByText('Tooltip content')
    expect(tooltip.style.backgroundColor).toBe('var(--color-panel-alt)')
    expect(tooltip.style.border).toContain('var(--color-border)')
  })
})
