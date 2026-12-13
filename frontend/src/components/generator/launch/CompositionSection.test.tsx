import { fireEvent, render, screen } from '@testing-library/react'
import { useState } from 'react'
import { describe, expect, it } from 'vitest'
import CompositionSection from './CompositionSection'

function Fixture({ errors = [] }: { errors?: string[] }) {
  const [llm, setLLM] = useState<any>({ indicator_filters: { modules: ['general', 'technical'] } })
  return <CompositionSection llm={llm} setLLMConfig={(p: any) => setLLM((v: any) => ({ ...v, ...p }))} configErrors={errors} />
}

describe('composition controls', () => {
  it('moves the full explanation into accessible help', () => {
    const text = 'El Generator aplica estas reglas antes del Cribado, independientemente del modelo. Una condición opcional solo cuenta si min_required la fuerza; el brief expresa intención, no reglas. Un patrón por línea (por ejemplo rsi_* o *vwap*); el timeframe se añade a la clave.'
    render(<Fixture />)
    expect(screen.queryByText(text)).toBeNull()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Composición obligatoria' }))
    expect(screen.getByRole('tooltip')).toHaveTextContent(text)
  })
  it('starts off and exposes only selected modules and pattern inputs when enabled', () => {
    render(<Fixture />)
    expect(screen.queryByLabelText('Patrones requeridos')).toBeNull()
    fireEvent.click(screen.getByLabelText('Composición obligatoria (operador)'))
    expect(screen.getByLabelText('general')).toBeTruthy()
    expect(screen.getByLabelText('technical')).toBeTruthy()
    expect(screen.queryByLabelText('orderflow')).toBeNull()
    fireEvent.change(screen.getByLabelText('Patrones requeridos'), { target: { value: 'rsi_*\nrsi_*' } })
    expect(screen.getByText('La regla required_indicator_patterns contiene entradas duplicadas')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('Patrones prohibidos'), { target: { value: 'rsi_*' } })
    expect(screen.getByText('El patrón rsi_* figura como requerido y prohibido')).toBeTruthy()
  })
  it('preserves blank lines while editing and validates trimmed patterns', () => {
    render(<Fixture />)
    fireEvent.click(screen.getByLabelText('Composición obligatoria (operador)'))
    const required = screen.getByLabelText('Patrones requeridos')
    fireEvent.change(required, { target: { value: ' rsi_* \n \n' } })
    expect(required).toHaveValue(' rsi_* \n \n')
    expect(screen.queryByRole('alert')).toBeNull()
    fireEvent.change(required, { target: { value: ' rsi_* \nrsi_*\n' } })
    expect(screen.getByRole('alert')).toHaveTextContent('La regla required_indicator_patterns contiene entradas duplicadas')
    fireEvent.change(screen.getByLabelText('Patrones prohibidos'), { target: { value: ' rsi_* ' } })
    expect(screen.getByText('El patrón rsi_* figura como requerido y prohibido')).toBeTruthy()
  })
  it('reports a required module removed from the selected modules', () => {
    function ChangingModules() {
      const [modules, setModules] = useState(['general', 'technical'])
      const [composition, setComposition] = useState<any>(undefined)
      return <><button onClick={() => setModules(['general'])}>Quitar technical</button><CompositionSection llm={{ indicator_filters: { modules }, composition }} setLLMConfig={(p: any) => setComposition(p.composition)} /></>
    }
    render(<ChangingModules />)
    fireEvent.click(screen.getByLabelText('Composición obligatoria (operador)'))
    fireEvent.click(screen.getByLabelText('technical'))
    fireEvent.click(screen.getByText('Quitar technical'))
    expect(screen.getByRole('alert')).toHaveTextContent('La regla required_modules: technical no tiene claves permitidas en el catálogo efectivo')
  })
  it('shows preflight configuration errors near the controls', () => {
    render(<Fixture errors={['composition: sin claves compatibles']} />)
    expect(screen.getByText('composition: sin claves compatibles')).toBeTruthy()
  })
})
