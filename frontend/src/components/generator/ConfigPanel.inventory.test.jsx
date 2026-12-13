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
      "button:button:Ayuda: Métricas de Cribado",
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
      "input:number:Base posición AUTO",
      "input:number:Capital AUTO",
      "input:number:Drawdown máximo AUTO",
      "input:number:Estancamiento máximo AUTO",
      "input:number:Extra opcional AUTO",
      "input:number:Indicadores máximos AUTO",
      "input:number:Indicadores mínimos AUTO",
      "input:number:Maker fee AUTO",
      "input:number:Max hold máximo AUTO",
      "input:number:Max hold mínimo AUTO",
      "input:number:Máximo de operaciones por día",
      "input:number:Máximo estrategias AUTO",
      "input:number:Máximo posición AUTO",
      "input:number:Mínimo automático por día",
      "input:number:PF mínimo AUTO",
      "input:number:Paso SL AUTO",
      "input:number:Piso PF del Cribado (solo experimentos)",
      "input:number:Piso automático de operaciones",
      "input:number:PnL promedio mínimo AUTO",
      "input:number:Pérdidas consecutivas máximas AUTO",
      "input:number:SL máximo AUTO",
      "input:number:SL mínimo AUTO",
      "input:number:Slippage AUTO",
      "input:number:TP1 máximo AUTO",
      "input:number:TP1 mínimo AUTO",
      "input:number:TP2 máximo AUTO",
      "input:number:TP2 mínimo AUTO",
      "input:number:Taker fee AUTO",
      "input:number:Trades mínimos AUTO",
      "input:number:Tramos activos mínimos %",
      "input:number:Win rate mínimo AUTO",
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
      "button:button:Ayuda: Actividad en Cribado",
      "button:button:Ayuda: Arquetipos habilitados",
      "button:button:Ayuda: Composición obligatoria",
      "button:button:Ayuda: Comprobar requisitos",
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
      "input:checkbox:General",
      "input:checkbox:OVERRIDE TEMPERATURA MANUAL",
      "input:checkbox:Order Flow",
      "input:checkbox:Prompt de sistema v2 (sin claims de rentabilidad)",
      "input:checkbox:Técnicos (RSI, MACD, ATR…)",
      "input:date:Fecha desde LLM",
      "input:date:Fecha hasta LLM",
      "input:number:Apalancamiento LLM",
      "input:number:Capital LLM",
      "input:number:Cuántas estrategias deben pasar todos los fitness targets para dar el run por exitoso y detenerlo automáticamente. Más bajo = termina antes. Ejemplo: 3 significa "encontrá 3 estrategias buenas y pará".",
      "input:number:Drawdown máximo permitido como porcentaje del capital. Mide la caída máxima desde un pico. Más bajo = más estricto. Recomendado: 10–20%. Un valor muy bajo puede descartar estrategias buenas por un mal período puntual.",
      "input:number:Iteraciones sin mejora del mejor fitness score antes de abortar el run por estancamiento. Más alto = más tolerante al estancamiento. Recomendado: 10–20. Poner 0 o un número alto para desactivar.",
      "input:number:Límite de gasto en API del LLM para este run (en USD). El run se detiene si se supera este costo estimado. Más alto = más iteraciones posibles. Ejemplo: 2.0 USD alcanza para ~40–80 iteraciones con Claude Haiku.",
      "input:number:Máximo de operaciones por día",
      "input:number:Máximo de pérdidas consecutivas permitidas. Controla el riesgo psicológico y de drawdown en rachas malas. Más bajo = más estricto. Recomendado: 5–8. Valores muy bajos pueden descartar estrategias rentables por rachas normales.",
      "input:number:Mínimo automático por día",
      "input:number:Número máximo de estrategias que el LLM va a generar y backtestar en este run. Más alto = más tiempo y costo. Rango típico: 20–100. El run para antes si se alcanza TARGET PASADAS o se agota el budget.",
      "input:number:Número máximo de fallos consecutivos (YAML inválido, backtest sin trades, error de parsing) antes de abortar el run. Evita gastar budget si el LLM está generando basura. Recomendado: 3–5.",
      "input:number:Número mínimo de operaciones que la estrategia debe ejecutar en el período de backtest. Evita aprobar estrategias con muy pocas muestras (no estadísticamente significativas). Recomendado: 30–100 según el rango de fechas.",
      "input:number:Piso PF del Cribado (solo experimentos)",
      "input:number:Piso automático de operaciones",
      "input:number:PnL promedio mínimo por trade en USD. Usá Activar para habilitar el filtro; 0 exige un promedio no perdedor, no lo desactiva.",
      "input:number:Porcentaje cerrado en TP1. Default 100% para evitar trailing/fees extra durante exploración.",
      "input:number:Porcentaje máximo de observaciones de equity sin nuevos máximos (incluye cierres parciales). No es tiempo transcurrido. 100 desactiva el filtro.",
      "input:number:Profit Factor mínimo aceptable: suma de ganancias / suma de pérdidas. PF > 1 = rentable. PF > 1.5 = bueno. PF > 2 = excelente. Más alto = más estricto. Recomendado para scalping: 1.3–1.6.",
      "input:number:RR máximo para TP1. Default 3.5: permite buscar trades con recorrido sin exigir objetivos imposibles.",
      "input:number:RR máximo para TP2.",
      "input:number:RR mínimo para TP1. Default 2.0: evita estrategias con edge aparente que no sobreviven fees/slippage.",
      "input:number:RR mínimo para TP2 si el LLM propone segundo objetivo.",
      "input:number:Ratio avg_win / avg_loss mínimo. Mide cuánto gana un trade ganador en relación a cuánto pierde un trade perdedor. Payout > 1 = gano más de lo que pierdo en promedio. Poner 0 para desactivar. Recomendado: 1.2–1.8 para scalping.",
      "input:number:Stop loss máximo permitido para el LLM. Default 1.5% para no matar setups por ruido en fast mode.",
      "input:number:Stop loss mínimo permitido para el LLM. Más bajo = trades más ajustados; demasiado bajo aumenta stop-outs por ruido.",
      "input:number:Tiempo máximo permitido para max_hold_seconds. 28800s = 8h. Default midpoint ≈ 14400s (4h).",
      "input:number:Tiempo mínimo permitido para max_hold_seconds. 7200s = 2h.",
      "input:number:Tramos activos mínimos %",
      "input:number:Win rate mínimo: porcentaje de trades que cierran en ganancia. Más alto = más estricto. Ojo: un WR alto no implica rentabilidad si el avg loss es mucho mayor que el avg win. Recomendado: 40–55% para scalping con R:R ≥ 1.5.",
      "input:radio:BOTH",
      "input:radio:Exploración clásica experimental",
      "input:radio:LONG",
      "input:radio:Milestone",
      "input:radio:SHORT",
      "select::Controla qué contexto histórico recibe el LLM. 'Sin memoria': no inyecta nada. 'Ganadoras': ejemplos de estrategias que pasaron fitness. 'Aprendizajes': lecciones agregadas (arquetipos, triggers, exits frecuentes). 'Ganadoras + aprendizajes': máximo contexto. El resultado de este run siempre se guarda en memoria si pasa fitness.",
      "select::Default deny durante exploración: evita que salidas por agotamiento cierren setups antes de medir edge base.",
      "select::Modelo LLM",
      "select::Para scalping/intraday default deny: el contexto no debe cerrar prematuramente trades del trigger.",
      "select::Proveedor LLM",
      "select::Tipos de trailing permitidos. Breakeven es el default más conservador; none desactiva trailing.",
      "textarea::STRATEGY BRIEF",
    ]
  `) })
})
