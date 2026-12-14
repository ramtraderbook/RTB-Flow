import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import RunHistory from './RunHistory'
import ProgressPanel from './ProgressPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { cleanup(); useGeneratorStore.setState(initial, true) })
const base = { status: 'completed', mode: 'manual', run_type: 'manual', total_tested: 10, total_passed: 0, total_failed: 10, elapsed_seconds: 87.29, date_from: '2026-09-01', date_to: '2026-09-30', backtest_mode: 'precise' }

it.each([{ run_type: 'auto' }, { launch_mode: 'auto' }, { mode: 'auto' }])('classifies and opens AUTO using explicit evidence %o', evidence => {
  const row = { ...base, ...evidence, run_id: 'gen_1797202612593745300' }
  useGeneratorStore.setState({ ...initial, status: 'stopped', progress: { elapsed_seconds: 999 }, loadHistory: vi.fn(), loadRun: vi.fn(), runHistory: [row, { ...base, run_id: 'gen_manual' }] }, true)
  render(<><RunHistory embedded /><ProgressPanel /></>)
  fireEvent.click(screen.getByRole('button', { name: 'AUTO' }))
  expect(screen.queryByRole('button', { name: 'gen_manual' })).not.toBeInTheDocument()
  const historyRow = screen.getByRole('button', { name: row.run_id }).closest('tr')!
  expect(within(historyRow).getByText(/Modo: AUTO/)).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: row.run_id }))
  expect(screen.getByText('GENERADOR AUTO')).toBeVisible()
  expect(within(screen.getByRole('region', { name: 'Estado de la corrida' })).getByText('Completada')).toBeVisible()
  expect(screen.getByText('Transcurrido: 1m 27s')).toBeVisible()
  expect(screen.getByText('10 testeadas')).toBeVisible()
  expect(screen.getByText('Generadas: Sin datos · requiere backend')).toBeVisible()
  expect(screen.getByText('0 de 10 testeadas pasaron los filtros')).toBeVisible()
  expect(screen.getByText(/Pasaron/).closest('.auto-live-breakdown')).toHaveTextContent('Pasaron 0')
  expect(screen.getByText(/Fallaron/).closest('.auto-live-breakdown')).toHaveTextContent('Fallaron 10')
  expect(screen.getByText('2026-09-01 → 2026-09-30')).toBeVisible()
  expect(screen.getByText('precise')).toBeVisible()
  expect(screen.queryByText('BACKTEST MANUAL')).not.toBeInTheDocument()
  expect(screen.queryByText('Run detenido manualmente')).not.toBeInTheDocument()
})

it('keeps an unmarked legacy row manual but displays its real state and counts', () => {
  useGeneratorStore.setState({ ...initial, status: 'stopped', progress: { elapsed_seconds: 999 }, loadHistory: vi.fn(), loadRun: vi.fn(), runHistory: [{ ...base, run_id: 'gen_unmarked' }] }, true)
  render(<><RunHistory embedded /><ProgressPanel /></>)
  fireEvent.click(screen.getByRole('button', { name: 'gen_unmarked' }))
  expect(screen.getByText('BACKTEST MANUAL')).toBeVisible()
  expect(screen.getByText('Transcurrido: 1m 27s')).toBeVisible()
  expect(screen.getByText('TESTEADAS').parentElement).toHaveTextContent('10')
  expect(screen.getByText('FALLARON').parentElement).toHaveTextContent('10')
  expect(screen.queryByText('Run detenido manualmente')).not.toBeInTheDocument()
})

it('does not classify a combinator-only row as AUTO', () => {
  useGeneratorStore.setState({ ...initial, status: 'stopped', loadHistory: vi.fn(), loadRun: vi.fn(), runHistory: [{ run_id: 'unknown', status: 'completed', run_type: 'combinator' }] }, true)
  render(<RunHistory embedded />)
  expect(screen.getByText(/Modo: TIPO DESCONOCIDO/)).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: 'AUTO' }))
  expect(screen.queryByRole('button', { name: 'unknown' })).not.toBeInTheDocument()
})

it('localizes live AUTO in_progress and retains controls', () => {
  useGeneratorStore.setState({ ...initial, runId: 'live', runType: 'auto', status: 'in_progress', progress: { tested: 1, total_strategies: 10 }, stopRun: vi.fn() }, true)
  render(<ProgressPanel />)
  expect(screen.getByText('Generando')).toBeVisible()
  expect(screen.queryByText('IN_PROGRESS')).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: 'Detener' })).toBeEnabled()
})
