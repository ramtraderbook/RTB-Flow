import { it, expect } from 'vitest'
import { ACCENT, CHROME_ACCENT, BORDER, PANEL, TEXT_SECONDARY, NEUTRAL } from './setupProbabilityTheme'

it('separates Neural chrome from probability and status colours', () => {
  expect([CHROME_ACCENT, BORDER, PANEL, TEXT_SECONDARY]).toEqual(['var(--color-primary)', 'var(--color-border)', 'var(--color-panel)', 'var(--color-text-secondary)'])
  expect([ACCENT, NEUTRAL]).toEqual(['#a78bfa', '#94a3b8'])
})
