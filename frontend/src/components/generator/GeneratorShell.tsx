import { useRef } from 'react'
import { useSearchParams } from 'react-router-dom'

export const generatorTabs = [
  ['launch', 'Lanzar'], ['live', 'En vivo'], ['results', 'Resultados'],
  ['history', 'Historial y comparación'], ['quality', 'Calidad'],
] as const
export type GeneratorTab = typeof generatorTabs[number][0]

export function useGeneratorTab(active: boolean) {
  const [params, setParams] = useSearchParams()
  const requested = params.get('tab')
  const tab = generatorTabs.find(([key]) => key === requested)?.[0] ?? (active ? 'live' : 'launch')
  const setTab = (next: GeneratorTab) => {
    const updated = new URLSearchParams(params)
    updated.set('tab', next)
    setParams(updated)
  }
  return { tab, setTab }
}

export default function GeneratorShell({ mode, onModeChange, tab, onTabChange }: {
  mode: 'auto' | 'llm'; onModeChange: (mode: 'auto' | 'llm') => void
  tab: GeneratorTab; onTabChange: (tab: GeneratorTab) => void
}) {
  const refs = useRef<Array<HTMLButtonElement | null>>([])
  return <>
    <header className="gen-header"><p className="gen-eyebrow">Generador</p><h1>Generador de estrategias</h1><p>Configurá la exploración y analizá cada búsqueda.</p></header>
    <div className="gen-segmented" aria-label="Modo de generación">
      {(['auto', 'llm'] as const).map(value => <button type="button" role="button" key={value} aria-label={value.toUpperCase()} aria-pressed={mode === value} onClick={() => onModeChange(value)}>{value.toUpperCase()}</button>)}
    </div>
    <div className="gen-tabs" role="tablist" aria-label="Secciones del generador">
      {generatorTabs.map(([key, label], index) => <button key={key} ref={el => { refs.current[index] = el }} type="button" role="tab" id={`gen-tab-${key}`} aria-controls="gen-panel" aria-selected={tab === key} tabIndex={tab === key ? 0 : -1} onClick={() => onTabChange(key)} onKeyDown={event => {
        let next = index
        if (event.key === 'ArrowRight') next = (index + 1) % generatorTabs.length
        else if (event.key === 'ArrowLeft') next = (index + generatorTabs.length - 1) % generatorTabs.length
        else if (event.key === 'Home') next = 0
        else if (event.key === 'End') next = generatorTabs.length - 1
        else return
        event.preventDefault(); onTabChange(generatorTabs[next][0]); refs.current[next]?.focus()
      }}>{label}</button>)}
    </div>
  </>
}
