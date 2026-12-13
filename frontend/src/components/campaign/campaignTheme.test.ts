import { it, expect } from 'vitest'
import { ACCENT, BORDER, PANEL, TEXT_SECONDARY, NEUTRAL, VERDICT_CHROME, OOS_STATUS_CHROME } from './campaignTheme'

it('uses Neural chrome while retaining data colours and alpha-compatible accent', () => {
  expect([ACCENT, BORDER, PANEL, TEXT_SECONDARY]).toEqual(['#4F46E5', 'var(--color-border)', 'var(--color-panel)', 'var(--color-text-secondary)'])
  expect(NEUTRAL).toBe('#94a3b8')
  expect(VERDICT_CHROME.FAIL.bg).toBe('#dc2626')
  expect(OOS_STATUS_CHROME.consumed.bg).toBe('#0e7490')
})
