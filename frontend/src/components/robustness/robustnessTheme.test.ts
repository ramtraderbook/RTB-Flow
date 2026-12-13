import { describe, expect, it } from 'vitest'
import { ACCENT, BORDER, PANEL, ROW_ALT, TEXT_SECONDARY, NEUTRAL, NEGATIVE } from './robustnessTheme'

describe('robustness theme', () => {
  it('uses Neural chrome without changing semantic data colors', () => {
    expect([ACCENT, BORDER, PANEL, ROW_ALT, TEXT_SECONDARY]).toEqual([
      'var(--color-primary)', 'var(--color-border)', 'var(--color-panel)',
      'var(--color-row-alt)', 'var(--color-text-secondary)',
    ])
    expect([NEUTRAL, NEGATIVE]).toEqual(['#94a3b8', '#ef4444'])
  })
})
