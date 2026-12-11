import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import ScopeSection from './ScopeSection'

const S = {
  checkRow: { display: 'flex', alignItems: 'center', gap: 6 },
  row: {},
  col: {},
  label: {},
  chip: () => ({}),
}

describe('ScopeSection lane radios', () => {
  it('keeps milestone and classic labels and gives both lane radios a 24px target', () => {
    render(<ScopeSection llm={{ launch_lane: 'milestone', direction: 'BOTH', trigger_timeframes: ['5m'], context_timeframes: ['1h'] }} setLLMConfig={() => {}} S={S} handleTriggerTF={() => {}} handleContextTF={() => {}} />)
    expect(screen.getByText('Milestone')).toBeInTheDocument()
    expect(screen.getByText('Exploración clásica experimental')).toBeInTheDocument()
    const radios = screen.getAllByRole('radio').filter((el) => el.getAttribute('name') === 'llm_lane')
    expect(radios).toHaveLength(2)
    for (const radio of radios) {
      expect(radio).toHaveStyle({ width: '24px', height: '24px' })
    }
  })
})
