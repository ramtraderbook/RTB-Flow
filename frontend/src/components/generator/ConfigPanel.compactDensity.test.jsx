import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.restoreAllMocks(); useGeneratorStore.setState(initial, true) })

function readRepo(relative) {
  try {
    return readFileSync(resolve(process.cwd(), relative), 'utf8')
  } catch {
    return ''
  }
}

describe('densidad compacta del lanzamiento', () => {
  it.each(['auto', 'llm'])('coloca las secciones de %s en una grilla y conserva la revisión', (mode) => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    render(<ConfigPanel mode={mode} />)
    const root = document.querySelector('.gen-compact-launch')
    expect(root).toBeTruthy()
    const sections = root.querySelector('.gen-launch-sections')
    expect(sections).toBeTruthy()
    expect(sections.querySelectorAll(':scope > .gen-form-section').length).toBeGreaterThanOrEqual(mode === 'llm' ? 5 : 8)
    expect(sections.className).toContain(mode === 'llm' ? 'gen-launch-sections--llm' : 'gen-launch-sections--auto')
    if (mode === 'auto') expect(sections.querySelector('[aria-label="Salidas"]')).toHaveClass('gen-row-span-2')
    if (mode === 'llm') {
      expect(sections.querySelector('[aria-label="01 / Hipótesis"]')).not.toHaveClass('gen-span-2')
      expect(sections.querySelector('.gen-advanced')).toHaveClass('gen-span-all')
      const budget = screen.getByRole('spinbutton', { name: 'MAX BUDGET USD' })
      expect(budget.closest('.gen-field-row')?.querySelector('select')).toBeNull()
    }
    const form = root.querySelector('.gen-launch-form')
    const review = screen.getByRole('complementary', { name: 'Revisión previa' })
    expect(form.compareDocumentPosition(review) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    const launch = screen.getByRole('button', { name: mode === 'llm' ? 'Lanzar búsqueda' : 'Lanzar búsqueda AUTO' })
    expect(form.compareDocumentPosition(launch) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('define 3-4 columnas de contenido, controles de 28px y foco sin zoom ni recorte', () => {
    const css = readRepo('src/styles/compact-launch.css')
    const source = readRepo('src/components/generator/ConfigPanel.tsx')
    expect(source).toContain("import '../../styles/compact-launch.css'")
    expect(css).toMatch(/grid-template-columns:\s*repeat\(4,\s*minmax\(0,\s*1fr\)\)/)
    expect(css).toMatch(/grid-template-columns:\s*repeat\(3,\s*minmax\(0,\s*1fr\)\)/)
    expect(css).toMatch(/grid-template-columns:\s*repeat\(2,\s*minmax\(0,\s*1fr\)\)/)
    expect(css).toMatch(/minmax\(180px,\s*240px\)/)
    expect(css).toMatch(/font-size:\s*13px/)
    expect(css).toMatch(/min-height:\s*28px/)
    expect(css).toMatch(/min-height:\s*24px/)
    expect(css).toMatch(/:focus-visible/)
    expect(css).toContain('.gen-theme.gen-theme .gen-compact-launch .gen-launch-layout :is(input[type="number"], input[type="date"], select)')
    expect(css).toContain('height: 30px')
    expect(css).toContain('grid-row: span 2')
    expect(css).toContain('gen-span-all')
    expect(css).not.toMatch(/zoom\s*:/)
    expect(css).not.toMatch(/scale\s*\(/)
    expect(css).not.toMatch(/overflow\s*:\s*hidden/)
    expect(css).not.toMatch(/display\s*:\s*none/)
  })
})

describe('salidas AUTO', () => {
  it('permite que el trailing envuelva el select dentro de la columna', () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    render(<ConfigPanel mode="auto" />)
    const select = screen.getByRole('combobox', { name: 'Tipo de trailing AUTO' })
    const row = select.closest('.gen-trailing-row')
    expect(row).toBeTruthy()
    expect(row.style.flexWrap).toBe('wrap')
    const css = readRepo('src/styles/compact-launch.css')
    expect(css).toMatch(/\.gen-trailing-row\s*\{[^}]*flex-wrap:\s*wrap/)
    expect(css).toMatch(/\.gen-trailing-row select\s*\{[^}]*max-width:\s*100%/)
    expect(css).not.toMatch(/\.gen-trailing-row[^}]*overflow\s*:\s*hidden/)
  })
})

describe('opciones avanzadas LLM', () => {
  const labeled = [
    ['combobox', 'MODO DE MEMORIA', 'Controla qué contexto histórico'],
    ['spinbutton', 'MIN PF', 'Profit Factor mínimo'],
    ['spinbutton', 'MAX DD %', 'Drawdown máximo'],
    ['spinbutton', 'MIN TRADES', 'Número mínimo de operaciones'],
    ['spinbutton', 'MIN WR %', 'Win rate mínimo'],
    ['spinbutton', 'MAX CONSEC', 'Máximo de pérdidas consecutivas'],
    ['spinbutton', 'MAX STAG %', 'Porcentaje máximo de observaciones'],
    ['spinbutton', 'MIN AVG PNL $', 'PnL promedio mínimo'],
    ['spinbutton', 'MIN PAYOUT', 'Ratio avg_win'],
    ['spinbutton', 'SL MIN %', 'Stop loss mínimo'],
    ['spinbutton', 'SL MAX %', 'Stop loss máximo'],
    ['spinbutton', 'TP1 RR MIN', 'RR mínimo para TP1'],
    ['spinbutton', 'TP1 RR MAX', 'RR máximo para TP1'],
    ['spinbutton', 'TP2 RR MIN', 'RR mínimo para TP2'],
    ['spinbutton', 'TP2 RR MAX', 'RR máximo para TP2'],
    ['spinbutton', 'MAX HOLD MIN S', 'Tiempo mínimo permitido'],
    ['spinbutton', 'MAX HOLD MAX S', 'Tiempo máximo permitido'],
    ['spinbutton', 'TP1 CLOSE %', 'Porcentaje cerrado en TP1'],
    ['combobox', 'TRAILING', 'Tipos de trailing'],
    ['combobox', 'CTX INVALIDATION', 'contexto no debe cerrar'],
    ['combobox', 'EXHAUSTION EXIT', 'salidas por agotamiento'],
    ['spinbutton', 'MAX ITERACIONES', 'Número máximo de estrategias'],
    ['spinbutton', 'TARGET PASADAS', 'Cuántas estrategias deben pasar'],
    ['spinbutton', 'MAX FALLOS CONSEC', 'Número máximo de fallos'],
    ['spinbutton', 'PATIENCE (iter)', 'Iteraciones sin mejora'],
  ]
  it('agrupa subsecciones y asocia cada rótulo visible sin perder el title', () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    render(<ConfigPanel mode="llm" />)
    const details = screen.getByText('Opciones avanzadas').closest('details')
    expect(details.querySelector('.gen-advanced-grid')).toBeTruthy()
    expect([...details.querySelectorAll('.gen-advanced-group > h3')].map((el) => el.textContent)).toEqual([
      'Funciones experimentales', 'planner y crítico', 'Memoria y arquetipos', 'Indicadores y módulos',
      'Filtros del Cribado', 'Objetivos de fitness', 'Salidas', 'Tamaño de posición', 'Capital y costos',
      'Notificación', 'Control de run y temperatura',
    ])
    for (const [role, name, title] of labeled) {
      const control = within(details).getByRole(role, { name })
      expect(control).toHaveAttribute('title', expect.stringContaining(title))
      expect(control.labels[0]).toHaveTextContent(name)
    }
    const css = readRepo('src/styles/compact-launch.css')
    expect(css).toMatch(/\.gen-advanced-grid\s*\{[\s\S]*?grid-template-columns:\s*repeat\(4,\s*minmax\(0,\s*1fr\)\)/)
    expect(css).toMatch(/@container gen-launch-form \(min-width: 1800px\) \{[\s\S]*?\.gen-theme \.gen-compact-launch \.gen-advanced-grid \{[^}]*display:\s*block;[^}]*column-count:\s*3;[^}]*column-gap:\s*16px;/)
    expect(css).toMatch(/@container gen-launch-form \(min-width: 1800px\) \{[\s\S]*?\.gen-theme \.gen-compact-launch \.gen-advanced-group \{[^}]*break-inside:\s*avoid;[^}]*margin-bottom:\s*8px;/)
    expect(css).not.toMatch(/gen-advanced-grid[^{]*\{[^}]*!important/)
  })
})

describe('presupuesto LLM', () => {
  it('asocia el rótulo visible MAX BUDGET USD al input y conserva el title', () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    render(<ConfigPanel mode="llm" />)
    const input = screen.getByRole('spinbutton', { name: 'MAX BUDGET USD' })
    expect(input).toHaveAttribute('step', '0.5')
    expect(input).toHaveAttribute('title', expect.stringContaining('Límite de gasto en API del LLM'))
    expect(input.labels).toHaveLength(1)
    expect(input.labels[0]).toHaveTextContent('MAX BUDGET USD')
  })
})
