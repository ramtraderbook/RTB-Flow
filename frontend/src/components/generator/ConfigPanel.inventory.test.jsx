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
    expect(screen.getByLabelText('STRATEGY BRIEF')).toHaveValue(expected)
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
      "button::▾FILTROS DE FITNESS",
      "button:button:Ayuda: Actividad en Cribado",
      "button:button:Ayuda: Caché y gates",
      "button:button:Ayuda: Depth en Cribado",
      "button:button:Ayuda: Ejecución de órdenes",
      "button:button:Ayuda: Métricas de Cribado",
      "button:button:Ayuda: Mínimo nocional",
      "button:button:Ayuda: Mínimo nocional",
      "button:button:Ayuda: Piso PF del Cribado",
      "button:button:PROBAR",
      "button:button:Restablecer valores iniciales",
      "input:checkbox:Activar filtro de PnL promedio AUTO",
      "input:checkbox:Depth",
      "input:checkbox:General",
      "input:checkbox:Order Flow",
      "input:date:Fecha desde AUTO",
      "input:date:Fecha hasta AUTO",
      "input:number:Apalancamiento AUTO",
      "input:number:Indicadores máximos AUTO",
      "input:number:Indicadores mínimos AUTO",
      "input:number:Max hold máximo AUTO",
      "input:number:Max hold mínimo AUTO",
      "input:number:Máximo estrategias AUTO",
      "input:number:Pérdidas consecutivas máximas AUTO",
      "input:number:Trades mínimos AUTO",
      "input:radio:BOTH",
      "input:radio:Convergencia (% capital)",
      "input:radio:LONG",
      "input:radio:Monto fijo (USD)",
      "input:radio:SHORT",
      "input:text:Base posición AUTO",
      "input:text:Capital AUTO",
      "input:text:Drawdown máximo AUTO",
      "input:text:Estancamiento máximo AUTO",
      "input:text:Extra opcional AUTO",
      "input:text:Maker fee AUTO",
      "input:text:Máximo de operaciones por día",
      "input:text:Máximo posición AUTO",
      "input:text:Mínimo automático por día",
      "input:text:PF mínimo AUTO",
      "input:text:Paso SL AUTO",
      "input:text:Piso PF del Cribado (solo experimentos)",
      "input:text:Piso automático de operaciones",
      "input:text:PnL promedio mínimo AUTO",
      "input:text:SL máximo AUTO",
      "input:text:SL mínimo AUTO",
      "input:text:Slippage AUTO",
      "input:text:TP1 máximo AUTO",
      "input:text:TP1 mínimo AUTO",
      "input:text:TP2 máximo AUTO",
      "input:text:TP2 mínimo AUTO",
      "input:text:Taker fee AUTO",
      "input:text:Tramos activos mínimos %",
      "input:text:Win rate mínimo AUTO",
      "select::Ejecución de órdenes",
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
      "button:button:Ayuda: Actividad en Cribado",
      "button:button:Ayuda: Arquetipos habilitados",
      "button:button:Ayuda: Composición obligatoria",
      "button:button:Ayuda: Comprobar requisitos",
      "button:button:Ayuda: Ejecución de órdenes",
      "button:button:Ayuda: Fallback del modelo",
      "button:button:Ayuda: Modo de ejecución LLM",
      "button:button:Ayuda: Modo de memoria",
      "button:button:Ayuda: Módulos de indicadores",
      "button:button:Ayuda: Objetivos de fitness",
      "button:button:Ayuda: Piso PF del Cribado",
      "button:button:Ayuda: Salidas avanzadas",
      "button:button:Ayuda: Tamaño de posición",
      "button:button:Ayuda: Temperatura adaptativa",
      "button:button:Breakout Confirmation",
      "button:button:Comprobar requisitos",
      "button:button:Mean Reversion / Rejection",
      "button:button:Momentum Continuation",
      "button:button:PROBAR",
      "button:button:Positioning Squeeze",
      "input:checkbox:Activar filtro de PnL promedio",
      "input:checkbox:Composición obligatoria (operador)",
      "input:checkbox:Excluir indicadores de Open Interest (OI)",
      "input:checkbox:General",
      "input:checkbox:OVERRIDE TEMPERATURA MANUAL",
      "input:checkbox:Order Flow",
      "input:checkbox:Prompt de sistema v2 (sin claims de rentabilidad)",
      "input:checkbox:Técnicos (RSI, MACD, ATR…)",
      "input:date:FECHA DESDE",
      "input:date:FECHA HASTA",
      "input:number:LEVERAGE",
      "input:number:MAX CONSEC",
      "input:number:MAX FALLOS CONSEC",
      "input:number:MAX HOLD MAX S",
      "input:number:MAX HOLD MIN S",
      "input:number:MAX ITERACIONES",
      "input:number:MIN TRADES",
      "input:number:PATIENCE (iter)",
      "input:number:TARGET PASADAS",
      "input:radio:BOTH",
      "input:radio:Exploración clásica experimental",
      "input:radio:LONG",
      "input:radio:Milestone",
      "input:radio:SHORT",
      "input:text:CAPITAL USDT",
      "input:text:MAX BUDGET USD",
      "input:text:MAX DD %",
      "input:text:MAX STAG %",
      "input:text:MIN AVG PNL $",
      "input:text:MIN PAYOUT",
      "input:text:MIN PF",
      "input:text:MIN WR %",
      "input:text:Máximo de operaciones por día",
      "input:text:Mínimo automático por día",
      "input:text:Piso PF del Cribado (solo experimentos)",
      "input:text:Piso automático de operaciones",
      "input:text:SL MAX %",
      "input:text:SL MIN %",
      "input:text:TP1 CLOSE %",
      "input:text:TP1 RR MAX",
      "input:text:TP1 RR MIN",
      "input:text:TP2 RR MAX",
      "input:text:TP2 RR MIN",
      "input:text:Tramos activos mínimos %",
      "select::CTX INVALIDATION",
      "select::EXHAUSTION EXIT",
      "select::Ejecución de órdenes",
      "select::MODEL",
      "select::MODO DE MEMORIA",
      "select::PROVIDER",
      "select::TRAILING",
      "textarea::STRATEGY BRIEF",
    ]
  `) })
})
