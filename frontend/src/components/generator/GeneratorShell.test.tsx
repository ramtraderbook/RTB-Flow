import { expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import path from 'node:path'
import GeneratorShell, { type GeneratorTab } from './GeneratorShell'

const css = readFileSync(path.resolve(__dirname, '../../styles/generator-theme.css'), 'utf8').replace(/\s+/g, ' ')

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
