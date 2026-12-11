import { afterEach, describe, it, vi, expect } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { computeAccessibleName } from 'dom-accessibility-api'
import ConfigPanel from './ConfigPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })
function inventory(mode) {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  const { container } = render(<ConfigPanel mode={mode} />)
  return [...container.querySelectorAll('input, select, textarea, button')]
    .filter(el => !el.closest('[data-brief-presets]'))
    .map(el => `${el.tagName.toLowerCase()}:${el.getAttribute('type') || ''}:${computeAccessibleName(el) || '(sin nombre)'}`)
    .sort()
}
describe('presets de hipótesis', () => {
  it.each([
    ['continuación', 'Explorar continuación de impulso con confirmación de flujo y control de riesgo.'],
    ['reversión', 'Investigar reversión a la media en extremos con confirmación de rechazo.'],
    ['ruptura', 'Investigar rupturas con confirmación y evitar señales en rango.'],
  ])('el preset %s completa el brief sin cambiar los demás campos', (preset, expected) => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    render(<ConfigPanel mode="llm" />)
    const before = useGeneratorStore.getState().config.llm
    fireEvent.click(screen.getByRole('button', { name: `Preset: ${preset}` }))
    const after = useGeneratorStore.getState().config.llm
    expect(after.strategy_brief).toBe(expected)
    expect(screen.getByLabelText('Brief de estrategia')).toHaveValue(expected)
    expect({ ...after, strategy_brief: before.strategy_brief }).toEqual(before)
    expect(screen.getByRole('button', { name: 'Preset: reversión' })).toBeInTheDocument()
  })
})
describe('nombres accesibles LLM', () => {
  it('identifica fechas, modelo y capital', () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
    render(<ConfigPanel mode="llm" />)
    for (const name of ['Fecha desde LLM', 'Fecha hasta LLM', 'Proveedor LLM', 'Modelo LLM', 'Capital LLM', 'Apalancamiento LLM']) {
      expect(screen.getByLabelText(name)).toBeInTheDocument()
    }
  })
})
describe('inventario de controles existentes', () => {
  it('AUTO', () => { expect(inventory('auto')).toMatchInlineSnapshot(`
    [
      "button::15m",
      "button::1h",
      "button::1m",
      "button::3m",
      "button::4h",
      "button::5m",
      "button::BEAR",
      "button::BULL",
      "button::Lanzar búsqueda AUTO",
      "button::RANGE",
      "button::TRANS",
      "button::▸FILTROS DE FITNESS (expandir)",
      "button:button:PROBAR",
      "input:checkbox:Depth",
      "input:checkbox:General",
      "input:checkbox:Order Flow",
      "input:date:Fecha desde AUTO",
      "input:date:Fecha hasta AUTO",
      "input:number:Apalancamiento AUTO",
      "input:number:Base posición AUTO",
      "input:number:Capital AUTO",
      "input:number:Extra opcional AUTO",
      "input:number:Indicadores máximos AUTO",
      "input:number:Indicadores mínimos AUTO",
      "input:number:Max hold máximo AUTO",
      "input:number:Max hold mínimo AUTO",
      "input:number:Máximo estrategias AUTO",
      "input:number:Máximo posición AUTO",
      "input:number:Paso SL AUTO",
      "input:number:SL máximo AUTO",
      "input:number:SL mínimo AUTO",
      "input:number:Slippage AUTO",
      "input:number:TP1 máximo AUTO",
      "input:number:TP1 mínimo AUTO",
      "input:number:TP2 máximo AUTO",
      "input:number:TP2 mínimo AUTO",
      "input:radio:BOTH",
      "input:radio:Convergencia (% capital)",
      "input:radio:LONG",
      "input:radio:Monto fijo (USD)",
      "input:radio:SHORT",
      "select::Tipo de take profit AUTO",
      "select::Tipo de trailing AUTO",
    ]
  `) })
  it('LLM', () => { expect(inventory('llm')).toMatchInlineSnapshot(`
    [
      "button::15m",
      "button::1D",
      "button::1h",
      "button::1h",
      "button::1m",
      "button::3m",
      "button::4h",
      "button::5m",
      "button::Lanzar búsqueda",
      "button:button:APLICAR DEFAULTS",
      "button:button:Breakout Confirmation",
      "button:button:Comprobar requisitos",
      "button:button:Mean Reversion / Rejection",
      "button:button:Momentum Continuation",
      "button:button:PROBAR",
      "button:button:Positioning Squeeze",
      "input:checkbox:Activar filtro de PnL promedio",
      "input:checkbox:General",
      "input:checkbox:OVERRIDE TEMPERATURA MANUAL",
      "input:checkbox:Order Flow",
      "input:checkbox:Prompt de sistema v2 (sin claims de rentabilidad)",
      "input:checkbox:Técnicos (RSI, MACD, ATR…)",
      "input:date:Fecha desde LLM",
      "input:date:Fecha hasta LLM",
      "input:number:Apalancamiento LLM",
      "input:number:Capital LLM",
      "input:number:MAX BUDGET USD",
      "input:number:MAX CONSEC",
      "input:number:MAX DD %",
      "input:number:MAX FALLOS CONSEC",
      "input:number:MAX HOLD MAX S",
      "input:number:MAX HOLD MIN S",
      "input:number:MAX ITERACIONES",
      "input:number:MAX STAG %",
      "input:number:MIN AVG PNL $",
      "input:number:MIN PAYOUT",
      "input:number:MIN PF",
      "input:number:MIN TRADES",
      "input:number:MIN WR %",
      "input:number:Máximo de operaciones por día",
      "input:number:Mínimo automático por día",
      "input:number:PATIENCE (iter)",
      "input:number:Piso PF del Cribado (solo experimentos)",
      "input:number:Piso automático de operaciones",
      "input:number:SL MAX %",
      "input:number:SL MIN %",
      "input:number:TARGET PASADAS",
      "input:number:TP1 CLOSE %",
      "input:number:TP1 RR MAX",
      "input:number:TP1 RR MIN",
      "input:number:TP2 RR MAX",
      "input:number:TP2 RR MIN",
      "input:number:Tramos activos mínimos %",
      "input:radio:BOTH",
      "input:radio:Exploración clásica experimental",
      "input:radio:LONG",
      "input:radio:Milestone",
      "input:radio:SHORT",
      "select::CTX INVALIDATION",
      "select::EXHAUSTION EXIT",
      "select::MODO DE MEMORIA",
      "select::Modelo LLM",
      "select::Proveedor LLM",
      "select::TRAILING",
      "textarea::Brief de estrategia",
    ]
  `) })
})
