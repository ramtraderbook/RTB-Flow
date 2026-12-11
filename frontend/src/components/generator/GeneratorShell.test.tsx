import { expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import GeneratorShell, { type GeneratorTab } from './GeneratorShell'
import TradeDetailDrawer from './TradeDetailDrawer'

vi.mock('../../hooks/useStrategyEquityCurve', () => ({ default: () => ({ curve: [], loading: false, error: null }) }))
vi.mock('./EquityCurveChart', () => ({ default: () => null }))

const css = readFileSync(path.resolve(__dirname, '../../styles/generator-theme.css'), 'utf8').replace(/\s+/g, ' ')

function relLum(rgb: [number, number, number]): number {
  const lin = (channel: number) => {
    const c = channel / 255
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  }
  const [r, g, b] = rgb.map(lin)
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

function parseColor(input: string): [number, number, number] {
  const hex = input.trim().match(/^#([0-9a-f]{6})$/i)
  if (hex) {
    const n = hex[1]
    return [parseInt(n.slice(0, 2), 16), parseInt(n.slice(2, 4), 16), parseInt(n.slice(4, 6), 16)]
  }
  const rgb = input.match(/rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/i)
  if (!rgb) throw new Error(`unparsed color ${input}`)
  return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])]
}

function contrast(fg: string, bg: string): number {
  const a = relLum(parseColor(fg))
  const b = relLum(parseColor(bg))
  const [hi, lo] = a > b ? [a, b] : [b, a]
  return (hi + 0.05) / (lo + 0.05)
}

function tinted(fg: string, base = '#0d1117', alpha = 0x18 / 255): string {
  const [r, g, b] = parseColor(fg)
  const [br, bg, bb] = parseColor(base)
  const mix = (c: number, d: number) => Math.round(c * alpha + d * (1 - alpha))
  return '#' + [mix(r, br), mix(g, bg), mix(b, bb)].map(n => n.toString(16).padStart(2, '0')).join('')
}

function trade(overrides: Record<string, unknown> = {}) {
  return {
    trade_idx: 2, trade_id: 't-2', id: 't-2', direction: 'LONG', exit_reason: 'time_exit',
    market_mode: 'RANGE', pnl_net: 12.5, pnl_gross: 13, pnl_pct: 1.2, entry_fee: 0.1, exit_fee: 0.1,
    fees: 0.2, entry_time: 1, exit_time: 2, entry_price: 100, exit_price: 101, duration_seconds: 60,
    max_favorable: 4, max_adverse: -1, position_size_usdt: 100, leverage: 2, is_partial: false,
    ...overrides,
  }
}

function renderShell(tab: GeneratorTab = 'launch') {
  const onTabChange = vi.fn()
  const onModeChange = vi.fn()
  render(<GeneratorShell mode="auto" onModeChange={onModeChange} tab={tab} onTabChange={onTabChange} />)
  return { onTabChange, onModeChange }
}

it('keeps mode and the five Spanish tabs on one wrapping toolbar without the redundant intro', () => {
  renderShell()
  const title = screen.getByRole('heading', { level: 1, name: 'Generador de estrategias' })
  const toolbar = title.closest('header')
  expect(toolbar).toHaveClass('gen-toolbar')
  const mode = screen.getByRole('group', { name: 'Modo de generación' })
  expect(mode).toHaveClass('gen-segmented')
  expect(toolbar).toContainElement(mode)
  expect(toolbar).toContainElement(screen.getByRole('tablist', { name: 'Secciones del generador' }))
  expect(screen.getByRole('button', { name: 'AUTO', pressed: true })).toBeVisible()
  expect(screen.getByRole('button', { name: 'LLM', pressed: false })).toBeVisible()
  expect(screen.queryByText(/^Generador$/)).not.toBeInTheDocument()
  expect(screen.queryByText('Configurá la exploración y analizá cada búsqueda.')).not.toBeInTheDocument()
  expect(css).toMatch(/\.gen-theme\.gen-theme \.gen-toolbar\s*\{[^}]*display:\s*flex[^}]*flex-wrap:\s*wrap/)
  expect(css).toMatch(/\.gen-theme\.gen-theme \.gen-toolbar :is\(\.gen-segmented,\.gen-tabs\) button\s*\{[^}]*min-height:\s*28px/)
})

it('compacts theme type, chrome and tab cards without zoom, scale or inner form-section padding', () => {
  expect(css).toMatch(/\.gen-theme\.gen-theme\s*\{[^}]*font-size:\s*13px[^}]*padding:\s*8px 12px 12px/)
  expect(css).toMatch(/\.gen-theme\.gen-theme :is\(\.gen-launch-form,\.gen-launch-review\)\s*\{[^}]*padding:\s*8px 10px/)
  expect(css).toMatch(/\.gen-theme\.gen-theme :is\(\.gen-live-card,\.gen-results-card,\.gen-results-summary,\.gen-detail-card,\.gen-trades-detail,\.gen-quality-card\)\s*\{[^}]*padding:\s*8px 10px/)
  expect(css).toMatch(/@media \(min-width:900px\)\s*\{[^}]*\.gen-theme\.gen-theme :is\(\.gen-live-kpis,\.gen-auto-kpis,\.gen-results-kpis\)\s*\{[^}]*repeat\(4,minmax\(0,1fr\)\)/)
  expect(css).not.toMatch(/zoom\s*:|transform\s*:\s*scale/)
  const afterOuterPadding = css.split('.gen-theme .gen-launch-form, .gen-theme .gen-launch-review, .gen-theme .gen-form-section, .gen-theme .gen-live-card { padding:var(--s6); }').at(-1) ?? ''
  const formSectionPadding = afterOuterPadding.split('}').filter(part => {
    const [selector, body] = part.split('{')
    return selector?.includes('.gen-form-section') && body?.includes('padding:')
  })
  expect(formSectionPadding).toEqual([])
})

it('preserves mode presses, Spanish tab names and arrow keyboard selection', () => {
  const { onTabChange } = renderShell('live')
  expect(screen.getAllByRole('tab').map(tab => tab.textContent)).toEqual([
    'Lanzar', 'En vivo', 'Resultados', 'Historial y comparación', 'Calidad',
  ])
  fireEvent.keyDown(screen.getByRole('tab', { name: 'En vivo' }), { key: 'ArrowRight' })
  expect(onTabChange).toHaveBeenCalledWith('results')
  fireEvent.keyDown(screen.getByRole('tab', { name: 'En vivo' }), { key: 'Home' })
  expect(onTabChange).toHaveBeenCalledWith('launch')
  expect(css).toMatch(/\.gen-theme :focus-visible\s*\{[^}]*var\(--focus\)/)
  expect(css).toContain('.gen-theme .gen-launch-form, .gen-theme .gen-launch-review, .gen-theme .gen-form-section, .gen-theme .gen-live-card { padding:var(--s6); }')
})

it('raises generator trade-drawer section headings to 12px with 4.5:1 on panel-alt', () => {
  const rule = css.match(/\.gen-theme aside\.bg-panel\.border-l \.bg-panel-alt\.border\.border-border > \.text-fg-muted\s*\{([^}]+)\}/)
  expect(rule?.[1]).toMatch(/font-size:\s*12px\s*!important/)
  expect(rule?.[1]).toMatch(/color:\s*var\(--muted\)\s*!important/)
  expect(rule?.[1]).not.toMatch(/#22c55e|#ef4444|#f59e0b|#22d3ee|#a855f7/i)
  const muted = css.match(/--muted:\s*(#[0-9A-Fa-f]{6})/)
  expect(contrast(muted?.[1] ?? '', '#0d1117')).toBeGreaterThanOrEqual(4.5)
})

it('lightens only the residual exit violet and makes the trade id 12px', () => {
  const { rerender } = render(<div className="gen-theme"><TradeDetailDrawer trade={trade()} strategyId={1} onClose={() => {}} /></div>)
  const badge = screen.getByText('time_exit')
  expect(contrast(badge.style.color, tinted(badge.style.color))).toBeGreaterThanOrEqual(4.5)
  expect(parseColor(badge.style.color)).not.toEqual(parseColor('#a855f7'))
  expect(parseColor(screen.getByText('LONG').style.color)).toEqual(parseColor('#22c55e'))
  const id = screen.getByText(/^ID /)
  expect(id).toHaveClass('gen-trade-id')
  expect(id.style.fontSize).toBe('12px')
  expect(contrast(id.style.color, '#111827')).toBeGreaterThanOrEqual(4.5)
  expect(css).toMatch(/\.gen-theme \.gen-exit-residual\s*\{[^}]*color:\s*#c084fc\s*!important/)
  expect(css).toMatch(/\.gen-theme \.gen-trade-id\s*\{[^}]*font-size:\s*12px\s*!important/)
  expect(css).not.toMatch(/\.gen-exit-residual\s*\{[^}]*(#22c55e|#ef4444)/i)
  rerender(<div className="gen-theme"><TradeDetailDrawer trade={trade({ exit_reason: 'stop_loss', pnl_net: -3, direction: 'SHORT' })} strategyId={1} onClose={() => {}} /></div>)
  expect(parseColor(screen.getByText('stop_loss').style.color)).toEqual(parseColor('#ef4444'))
  expect(parseColor(screen.getByText('SHORT').style.color)).toEqual(parseColor('#ef4444'))
})
