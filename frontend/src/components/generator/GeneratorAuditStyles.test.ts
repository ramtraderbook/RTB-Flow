import { describe, expect, it } from 'vitest'
import { readFileSync } from 'node:fs'
import path from 'node:path'

const css = readFileSync(path.resolve(__dirname, '../../styles/generator-theme.css'), 'utf8').replace(/\s+/g, ' ')

describe('generator audit responsive and accessible styling', () => {
  it('uses a two-column KPI breakpoint and contains results overflow', () => {
    expect(css).toMatch(/max-width:1179px[\s\S]*?gen-live-kpis,.gen-auto-kpis,.gen-results-kpis[\s\S]*?repeat\(2,minmax\(0,1fr\)\)/)
    expect(css).toMatch(/gen-results-layout > \*[\s\S]*?min-width:0/)
    expect(css).toMatch(/gen-strategy-scroll\s*\{[^}]*overflow-x:auto/)
  })
  it('uses scoped token styles and focus for the strategy table and sans funnel labels', () => {
    expect(css).toMatch(/gen-strategy-table th\s*\{[^}]*var\(--elevated\)[^}]*var\(--secondary\)/)
    expect(css).toMatch(/gen-theme :focus-visible\s*\{[^}]*var\(--focus\)/)
    expect(css).toMatch(/Embudo de iteraciones[^}]*font-family:system-ui/)
  })
})
