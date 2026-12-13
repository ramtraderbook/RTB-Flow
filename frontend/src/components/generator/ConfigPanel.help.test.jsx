import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.restoreAllMocks(); useGeneratorStore.setState(initial, true) })

it('conserva las explicaciones avanzadas en ayudas accesibles', () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  render(<ConfigPanel mode="llm" />)
  const checks = [
    ['Ayuda: Actividad en Cribado', 'MIN TRADES mayor que 0 reemplaza el mínimo automático. Con 0: máximo entre piso y mínimo diario × días (redondeado hacia arriba). Cobertura sobre hasta 10 tramos de la ventana.'],
    ['Ayuda: Piso PF del Cribado', 'Solo permite que las casi-candidatas lleguen al Replay; nunca aprueba. La aprobación sigue requiriendo que el PF del Replay sea mayor o igual al mínimo de fitness.'],
    ['Ayuda: Comprobar requisitos', 'Sin llamadas al modelo ni consumo de tokens. Iniciar LLM vuelve a verificar cache, proveedor y modelo antes de crear el run.'],
    ['Ayuda: Modo de ejecución LLM', 'Classic explora sin la identidad ni los gates del milestone; no constituye aprobación financiera. Los finalistas requieren Replay fresco.'],
    ['Ayuda: Fallback del modelo', 'Ante falta de créditos de OpenCode Zen, el fallback usa OpenAI gpt-6.1-sol.'],
    ['Ayuda: Arquetipos habilitados', 'Round-robin sobre todos los arquetipos canónicos (default).'],
    ['Ayuda: Modo de memoria', 'El LLM no recibe contexto de runs anteriores. El resultado de este run siempre se guarda en memoria si pasa fitness.'],
    ['Ayuda: Módulos de indicadores', 'Depth no está disponible para LLM: Cribado no tiene feed depth.'],
    ['Ayuda: Objetivos de fitness', 'Tus filtros se aplican dos veces. 1) Prefiltro en Cribado: descartan candidatas sobre métricas aproximadas. 2) Aprobación en Replay completo: se vuelven a aplicar sobre fills fieles; solo eso cuenta como aprobada. MIN TRADES en 0 = mínimo automático en el Cribado según la ventana (0,15 por día, piso 5). MIN WR y MIN PAYOUT en 0 = sin ese filtro (así vienen por defecto). MIN AVG PNL tiene un interruptor y arranca apagado; al activarlo, 0 exige un promedio no perdedor. MAX STAG % en 100 = sin ese filtro (por defecto): mide observaciones de equity sin un nuevo máximo, incluidos cierres parciales; no mide tiempo transcurrido.'],
    ['Ayuda: Salidas avanzadas', 'Defaults permisivos para exploración: dan espacio al trade sin volver a TP basura ni cierres prematuros.max_hold es el tiempo máximo en posición: si no toca SL/TP antes, se cierra por tiempo.'],
    ['Ayuda: Tamaño de posición', 'La configuración de tamaño de posición no está disponible en este formulario LLM.'],
    ['Ayuda: Temperatura adaptativa', 'Default: temperatura adaptativa (proporcional al run). Exploración inicial 0.7 → refinamiento 0.3 → 0.8 si se estanca → 0.5 después del primer pass.'],
  ]
  for (const [label, text] of checks) {
    expect(screen.queryByText(text)).not.toBeInTheDocument()
    const trigger = screen.getByRole('button', { name: label })
    fireEvent.focus(trigger)
    expect(screen.getByRole('tooltip').textContent.replace(/\s+/g, ' ').trim()).toBe(text)
    if (label === 'Ayuda: Objetivos de fitness') {
      expect(screen.getByText('Prefiltro en Cribado').tagName).toBe('B')
      expect(screen.getByText('Aprobación en Replay completo').tagName).toBe('B')
    }
    fireEvent.blur(trigger)
  }
})

it('mantiene los valores dinámicos de memoria y arquetipos en las ayudas', () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  render(<ConfigPanel mode="llm" />)
  const memory = screen.getByTitle(/Controla qué contexto histórico recibe el LLM/)
  const trigger = screen.getByRole('button', { name: 'Ayuda: Modo de memoria' })
  for (const [mode, text] of [
    ['winners', 'Inyecta hasta 5 ganadoras (mejores por PF) como referencia. El resultado de este run siempre se guarda en memoria si pasa fitness.'],
    ['lessons', 'Inyecta aprendizajes agregados: arquetipos, triggers y exits con edge histórico. El resultado de este run siempre se guarda en memoria si pasa fitness.'],
    ['both', 'Lecciones agregadas + hasta 5 ganadoras. Máximo contexto. El resultado de este run siempre se guarda en memoria si pasa fitness.'],
  ]) {
    fireEvent.change(memory, { target: { value: mode } })
    expect(screen.queryByText(text)).not.toBeInTheDocument()
    fireEvent.focus(trigger)
    expect(screen.getByRole('tooltip')).toHaveTextContent(text)
    fireEvent.blur(trigger)
  }
  fireEvent.click(screen.getByRole('button', { name: 'Momentum Continuation' }))
  const text = 'Round-robin restringido a 1 arquetipo(s).'
  expect(screen.queryByText(text)).not.toBeInTheDocument()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Arquetipos habilitados' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent(text)
})

it('conserva la advertencia de ventanas de la revisión', () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  useGeneratorStore.setState({ llmPreflight: { ready: false } })
  render(<ConfigPanel mode="llm" />)
  const text = 'Ventanas de la última revisión; pueden no corresponder a la configuración actual.'
  expect(screen.queryByText(text)).not.toBeInTheDocument()
  fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Ventanas de revisión' }))
  expect(screen.getByRole('tooltip')).toHaveTextContent(text)
})

it('ubica las ayudas AUTO junto a cada advertencia sin aplicar el estilo de botón del rail', () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  render(<div className="gen-theme"><ConfigPanel mode="auto" /></div>)
  const generatorTheme = readFileSync(resolve(process.cwd(), 'src/styles/generator-theme.css'), 'utf8')
  const railSelector = generatorTheme.match(/([^{}]+)\s*\{\s*display:block;\s*box-sizing:border-box;\s*width:100%;\s*min-height:28px/)[1].trim()
  for (const [label, text] of [
    ['Ayuda: Caché y gates', 'Caché y gates: sin verificación previa en AUTO.'],
    ['Ayuda: Depth en Cribado', 'Depth no disponible en Cribado; requiere Replay.'],
    ['Ayuda: Métricas de Cribado', 'Cribado aprox.; no aprueba, requiere Replay fresco.'],
  ]) {
    const trigger = screen.getByRole('button', { name: label })
    expect(trigger.parentElement).toHaveTextContent(text)
    expect(trigger.matches(railSelector)).toBe(false)
  }
})

it('ubica la ayuda de temperatura junto a la etiqueta del checkbox', () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  render(<ConfigPanel mode="llm" />)
  const trigger = screen.getByRole('button', { name: 'Ayuda: Temperatura adaptativa' })
  expect(trigger.parentElement).toHaveTextContent('OVERRIDE TEMPERATURA MANUAL')
  expect(trigger.parentElement.querySelector('input[type="checkbox"]')).toBeInTheDocument()
  expect(trigger.parentElement).toHaveStyle({ display: 'flex' })
})

it('conserva advertencias AUTO completas en ayudas', () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  render(<ConfigPanel mode="auto" />)
  fireEvent.click(screen.getByRole('button', { name: 'Revisar' }))
  for (const [label, text] of [
    ['Ayuda: Caché y gates', 'Caché y gates de fidelidad: sin verificación previa en AUTO.'],
    ['Ayuda: Depth en Cribado', 'Depth no está disponible en Cribado; requiere Replay fresco.'],
    ['Ayuda: Métricas de Cribado', 'Cribado: métricas aproximadas; no aprueba estrategias. Los finalistas requieren Replay Nautilus fresco.'],
    ['Ayuda: Revisión AUTO', 'Revisión previa actualizada · sin verificación de caché.'],
  ]) {
    expect(screen.queryByText(text)).not.toBeInTheDocument()
    const trigger = screen.getByRole('button', { name: label })
    fireEvent.focus(trigger)
    expect(screen.getByRole('tooltip')).toHaveTextContent(text)
    fireEvent.blur(trigger)
  }
})
