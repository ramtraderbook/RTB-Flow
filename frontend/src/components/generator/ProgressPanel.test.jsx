import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import ProgressPanel from './ProgressPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { cleanup(); useGeneratorStore.setState(initial, true) })
function setup(status, progress = {}) {
  const stopRun = vi.fn()
  useGeneratorStore.setState({ status, runType: 'auto', runId: 'auto-1', stopRun, progress: { total_strategies: 50, tested: 18, passed: 4, failed: 14, ...progress } })
  render(<ProgressPanel />)
  return stopRun
}
describe('AUTO: comportamiento existente', () => {
  it('muestra progreso y permite detener, pero no pausar ni reanudar', () => {
    const stop = setup('backtesting', { current_strategy: 'estrategia_18' })
    expect(screen.getByText('GENERADOR AUTO')).toBeInTheDocument()
    expect(screen.getByText(/Testeando: estrategia_18/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Pausar' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Reanudar' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Detener' }))
    expect(stop).toHaveBeenCalledOnce()
  })
  it('sin progreso detallado no inventa estrategia activa', () => {
    setup('generating', { current_strategy: '' })
    expect(screen.queryByText(/Testeando:/)).not.toBeInTheDocument()
  })
  it.each([['completed', 'COMPLETADO'], ['stopped', 'DETENIDO'], ['error', 'ERROR']])('muestra estado %s', (status, label) => {
    setup(status, status === 'error' ? { error_message: 'Error de prueba' } : {})
    expect(screen.getByText(label)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Detener' })).not.toBeInTheDocument()
    if (status === 'error') expect(screen.getByText('Error de prueba')).toBeInTheDocument()
  })
})
describe('AUTO: presentación honesta', () => {
  it('muestra tabla vacía durante el run, etapas y telemetría ausente', () => {
    setup('backtesting', { current_strategy: 'estrategia_18' })
    expect(screen.getByText('Los resultados se cargan al terminar la corrida')).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: /PF aprox\./ })).toBeInTheDocument()
    expect(screen.getByText('Ranking / fitness')).toBeInTheDocument()
    expect(screen.getAllByText('Sin datos · requiere backend').length).toBeGreaterThan(0)
    expect(screen.getByText(/18 de 50 estrategias/)).toBeInTheDocument()
  })
  it('no presenta métricas Replay como Cribado aproximado', () => {
    useGeneratorStore.setState({ selectedRunId: 'auto-1', allResults: [{ strategy_id: 'a', strategy_name: 'replay', result_class: 'VALIDATED', profit_factor: 8.76 }] })
    setup('completed')
    expect(screen.getByText('replay')).toBeInTheDocument()
    expect(screen.queryByText('8,76')).not.toBeInTheDocument()
  })
  it.each(['completed', 'stopped'])('ofrece resultados al estar %s', status => {
    setup(status)
    expect(screen.getByRole('link', { name: /Ver en Resultados/ })).toHaveAttribute('href', '?tab=results')
  })
})
