import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import LLMOutcomeBadge from './LLMOutcomeBadge'

describe('LLMOutcomeBadge', () => {
  it('identifies duplicate outcomes separately from skipped iterations', () => {
    render(<LLMOutcomeBadge outcome="duplicate" />)
    expect(screen.getByText('DUPLICADA')).toHaveAttribute('title', expect.stringContaining('ventana'))
  })

  it('does not present a Cribado pass as financial approval', () => {
    render(<LLMOutcomeBadge outcome="pass" />)
    expect(screen.getByText('PASS')).toHaveAttribute('title', expect.stringContaining('no implica aprobación'))
  })

  it('preserves skipped outcomes', () => {
    render(<LLMOutcomeBadge outcome="skipped" />)
    expect(screen.getByText('SKIPPED')).toBeInTheDocument()
  })
})
