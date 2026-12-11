import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import RunHistory, { stageSummary } from './RunHistory'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => useGeneratorStore.setState(initial, true))

const milestone = {
  run_id: 'ms',
  run_type: 'llm',
  status: 'completed',
  lane: 'milestone',
  provider: 'zen',
  model: 'model-x',
  iterations_completed: 10,
  max_iterations: 10,
  total_passed: 1,
  validated_count: 1,
  candidates_count: 1,
  total_cost_usd: 0.1177134,
  elapsed_seconds: 90,
  created_at: '2026-12-10T21:15:00',
  completed_at: '2026-12-10T21:16:30',
}

it('keeps stageSummary intact for comparison and other consumers', () => {
  expect(stageSummary(milestone)).toBe('10/10 terminadas · Pasaron Cribado: 1 · 1 fila guardada · 1 validada (clase)')
  useGeneratorStore.setState({
    ...initial,
    loadHistory: vi.fn(),
    runHistory: [milestone, { ...milestone, run_id: 'ms2', total_passed: 0, candidates_count: 0, validated_count: 0 }],
    llmHistory: [milestone],
  }, true)
  render(<RunHistory embedded />)
  fireEvent.click(screen.getByRole('checkbox', { name: 'Comparar ms' }))
  fireEvent.click(screen.getByRole('checkbox', { name: 'Comparar ms2' }))
  fireEvent.click(screen.getByRole('button', { name: 'Comparar (2/4)' }))
  const comparison = screen.getByRole('region', { name: 'Comparación de runs' })
  expect(within(comparison).getByText('Etapas')).toBeVisible()
  expect(within(comparison).getByText('10/10 terminadas · Pasaron Cribado: 1 · 1 fila guardada · 1 validada (clase)')).toBeVisible()
  expect(within(comparison).getAllByText('0,118 USD').length).toBeGreaterThan(0)
  expect(within(comparison).getAllByText('1m 30s').length).toBeGreaterThan(0)
})

it('replaces the wrapping etapas sentence with compact labeled counts at history widths', () => {
  useGeneratorStore.setState({ ...initial, loadHistory: vi.fn(), runHistory: [milestone], llmHistory: [milestone] }, true)
  render(<RunHistory embedded />)
  const scroll = document.querySelector('.gen-history-scroll')
  const table = within(scroll as HTMLElement).getByRole('table')
  expect(table.style.width).toBe('100%')
  expect(table.style.width).not.toBe('max-content')
  expect(Number.parseFloat(table.style.minWidth)).toBeGreaterThan(390)
  expect(Number.parseFloat(table.style.minWidth)).toBeLessThan(1366)
  expect(table.querySelector('[style*="max-width: 280px"]')).toBeNull()
  expect(within(table).queryByRole('columnheader', { name: 'Etapas' })).not.toBeInTheDocument()
  for (const name of ['Pasaron Cribado', 'Guardadas', 'Validadas (clase)']) {
    const header = within(table).getByRole('columnheader', { name })
    expect(header).toBeVisible()
    expect(header.style.whiteSpace).toBe('normal')
    expect(header.style.overflow).not.toBe('hidden')
    expect(header.style.textOverflow).not.toBe('ellipsis')
  }
  const pass = within(table).getByRole('cell', { name: 'Pasaron Cribado: 1' })
  const saved = within(table).getByRole('cell', { name: '1 fila guardada' })
  const validated = within(table).getByRole('cell', { name: '1 validada (clase)' })
  expect(pass).toHaveTextContent(/^1$/)
  expect(saved).toHaveTextContent(/^1$/)
  expect(validated).toHaveTextContent(/^1$/)
  expect(table.textContent).not.toContain('Pasaron Cribado:')
  expect(table.textContent).not.toContain('filas guardadas')
  expect(table.textContent).not.toContain('validada (clase)')
  expect(screen.getByText(/Validada \(clase\) no es aprobación financiera/)).toBeVisible()
  expect(screen.getByText(/Pasaron Cribado no son filas guardadas/)).toBeVisible()
  expect(screen.getByText(/Terminadas incluyen fallos/)).toBeVisible()
  const provider = screen.getByText('zen / model-x').closest('td') as HTMLElement
  const start = screen.getByText('10/12/2026 21:15').closest('td') as HTMLElement
  for (const cell of [provider, start, pass, saved, validated]) {
    expect(cell.style.overflow).not.toBe('hidden')
    expect(cell.style.textOverflow).not.toBe('ellipsis')
  }
  expect(provider.style.whiteSpace).toBe('normal')
  expect(start.style.whiteSpace).toBe('normal')
  expect(pass.style.whiteSpace).toBe('nowrap')
  expect(pass.className).toContain('gen-history-number')
})
