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
function setupShared(runType, status, progress = {}) {
  const actions = { stopRun: vi.fn(), pauseRun: vi.fn(), resumeRun: vi.fn() }
  useGeneratorStore.setState({ runType, status, runId: 'shared-1', ...actions, progress: progress === null ? null : { total_strategies: 10, tested: 3, passed: 2, failed: 1, ...progress } })
  render(<ProgressPanel terminalElapsedSeconds={65} />)
  return actions
}
describe('MANUAL y LLM: caracterización', () => {
  it.each([
    ['', 'Cargando aggTrades desde disco...'],
    ['calentando', 'Calentando indicadores y contexto...'],
    ['testing abc', 'Backtesting: testing abc'],
  ])('manual activo: fase %s', (strategy, message) => {
    const actions = setupShared('manual', 'generating', { current_strategy: strategy })
    expect(screen.getByText('BACKTEST MANUAL')).toBeInTheDocument()
    expect(screen.getByText(message)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Pausar' })).toBeDisabled()
    expect(screen.getByRole('button', { name: 'Reanudar' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Detener' }))
    expect(actions.stopRun).toHaveBeenCalledOnce()
  })
  it.each([['completed', 'Backtest completado — resultados listos'], ['stopped', 'Run detenido manualmente'], ['error', 'error manual']])('manual %s', (status, message) => {
    setupShared('manual', status, { error_message: status === 'error' ? message : '' })
    expect(screen.getByText(message)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Detener' })).not.toBeInTheDocument()
    expect(screen.getByText('Transcurrido: 1m 5s')).toBeInTheDocument()
  })
  it('LLM genera, muestra tiempo restante y permite pausar o detener', () => {
    const actions = setupShared('llm', 'generating', { estimated_remaining_seconds: 65 })
    expect(screen.getByText('Generando estrategia con LLM...')).toBeInTheDocument()
    expect(screen.getByText('~1m 5s restantes')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Pausar' }))
    fireEvent.click(screen.getByRole('button', { name: 'Detener' }))
    expect(actions.pauseRun).toHaveBeenCalledOnce()
    expect(actions.stopRun).toHaveBeenCalledOnce()
    expect(screen.getByRole('button', { name: 'Reanudar' })).toBeDisabled()
  })
  it('LLM backtesting muestra iteración', () => {
    setupShared('llm', 'backtesting', { current_strategy: 'ejemplo' })
    expect(screen.getByText('Iteración: ejemplo')).toBeInTheDocument()
    expect(screen.getByText('Backtesting')).toBeInTheDocument()
  })
  it('LLM pausado permite reanudar', () => {
    const actions = setupShared('llm', 'paused')
    expect(screen.getByRole('button', { name: 'Pausar' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Reanudar' }))
    expect(actions.resumeRun).toHaveBeenCalledOnce()
  })
  it.each([
    ['completed', {}, 'Run LLM completado — 2 estrategias pasaron'],
    ['completed', { stop_reason: 'repeated_abstention' }, 'Detenido por abstenciones consecutivas'],
    ['completed', { terminal_reason: 'repeated_abstention' }, 'Detenido por abstenciones consecutivas'],
    ['error', { error_message: 'error llm' }, 'error llm'],
  ])('LLM terminal %s', (status, progress, message) => {
    setupShared('llm', status, progress)
    expect(screen.getByText(message)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Detener' })).not.toBeInTheDocument()
  })
  it('con tipo desconocido conserva el progreso AUTO de respaldo', () => {
    setupShared(null, 'backtesting', { current_strategy: 'fallback' })
    expect(screen.getByText('GENERADOR')).toBeInTheDocument()
    expect(screen.getByText('Testeando: fallback')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Pausar' })).toBeDisabled()
  })
  it('LLM detenido sin progreso muestra aviso', () => {
    setupShared('llm', 'stopped', null)
    expect(screen.getByText('Run LLM en curso — ver detalles en el panel de iteraciones')).toBeInTheDocument()
    expect(screen.getByText('DETENIDO')).toBeInTheDocument()
  })
})
describe('AUTO: comportamiento existente', () => {
  it('muestra progreso y permite detener, pero no pausar ni reanudar', () => {
    const stop = setup('backtesting', { current_strategy: 'estrategia_18' })
    expect(screen.getByText('GENERADOR AUTO')).toBeInTheDocument()
    expect(screen.getByText(/Testeando: estrategia_18/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Pausar' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Reanudar' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Detener' }))
    expect(stop).toHaveBeenCalledOnce()
  })
  it('sin progreso detallado no inventa estrategia activa', () => {
    setup('generating', { current_strategy: '' })
    expect(screen.queryByText(/Testeando:/)).not.toBeInTheDocument()
  })
  it.each([['completed', 'Completada'], ['stopped', 'Detenida'], ['error', 'Fallida']])('muestra estado %s', (status, label) => {
    setup(status, status === 'error' ? { error_message: 'Error de prueba' } : {})
    expect(screen.getByText(label)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Detener' })).not.toBeInTheDocument()
    if (status === 'error') expect(screen.getByText('Error de prueba')).toBeInTheDocument()
  })
})
describe('AUTO: presentación honesta', () => {
  it('informa testeadas cuando las generadas son desconocidas', () => {
    setup('completed', { total_strategies: 0, tested: 10, passed: 0 })
    expect(screen.getByText('10 testeadas')).toBeInTheDocument()
    expect(screen.getByText('0 de 10 testeadas pasaron los filtros')).toBeInTheDocument()
  })
  it('oculta métricas indefinidas sin trades, preservando fitness y ceros reales', () => {
    useGeneratorStore.setState({ selectedRunId: 'auto-1', allResults: [
      { strategy_id: 1, strategy_name: 'Sin trades', result_class: 'SCREENING', total_trades: 0, profit_factor: 0, win_rate: 0, max_drawdown_pct: 0, ret_dd_ratio: 0, stagnation_pct: 100, fitness_score: 0 },
      { strategy_id: 2, strategy_name: 'Con trades', result_class: 'SCREENING', total_trades: 1, profit_factor: 0, win_rate: 0, max_drawdown_pct: 0, ret_dd_ratio: 0, stagnation_pct: 0 },
    ] })
    setup('completed')
    const row = screen.getByText('Sin trades').closest('tr')
    expect(row.querySelectorAll('[title="sin trades"]')).toHaveLength(5)
    expect(row).toHaveTextContent('0,000')
    expect(screen.getByText('Con trades').closest('tr')).toHaveTextContent('0,00')
  })
  it('muestra tabla vacía durante el run, etapas y telemetría ausente', () => {
    setup('backtesting', { current_strategy: 'estrategia_18' })
    expect(screen.getByText('Los resultados se cargan al terminar la corrida')).toBeInTheDocument()
    expect(screen.getByRole('columnheader', { name: /PF aprox\./ })).toBeInTheDocument()
    expect(screen.getByText('Ranking / fitness')).toBeInTheDocument()
    expect(screen.getAllByText('Sin datos · requiere backend').length).toBeGreaterThan(0)
    expect(screen.getByText(/18 de 50 estrategias/)).toBeInTheDocument()
  })
  it('expone las aclaraciones de progreso y telemetría mediante ayuda', () => {
    setup('backtesting')
    const cases = [
      ['Ayuda: Estado inferido', 'Estado inferido del progreso recibido'],
      ['Ayuda: Estado de Generando estrategias', 'Completada (inferida) · Sin datos · requiere backend'],
      ['Ayuda: Estado de Backtesting', 'En curso (inferida) · Sin datos · requiere backend'],
      ['Ayuda: Estado de Ranking / fitness', 'Estado no disponible · Sin datos · requiere backend'],
      ['Ayuda: Historial de eventos', 'Historial de eventos · heartbeat · duración de etapas: Sin datos · requiere backend'],
    ]
    for (const [label, full] of cases) {
      expect(screen.queryByText(full)).not.toBeInTheDocument()
      const button = screen.getByRole('button', { name: label })
      fireEvent.focus(button)
      expect(screen.getByRole('tooltip')).toHaveTextContent(full)
      fireEvent.blur(button)
    }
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
