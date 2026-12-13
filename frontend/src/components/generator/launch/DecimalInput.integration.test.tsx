import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import ConfigPanel from '../ConfigPanel'
import { useGeneratorStore } from '../../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('AUTO conserva el valor visible y lanzado al editar taker fee', () => {
  const startRun = vi.fn()
  useGeneratorStore.setState({ startRun })
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  render(<ConfigPanel mode="auto" />)
  const input = screen.getByLabelText('Taker fee AUTO')
  fireEvent.focus(input)
  fireEvent.change(input, { target: { value: '1e-3' } })
  expect(useGeneratorStore.getState().config.taker_fee).toBe(0.001)
  fireEvent.change(input, { target: { value: 'abc' } })
  expect(input).toHaveAttribute('aria-invalid', 'true')
  fireEvent.blur(input)
  expect(input).toHaveValue('0,001')
  expect(input).not.toHaveAttribute('aria-invalid')
  expect(useGeneratorStore.getState().config.taker_fee).toBe(0.001)
  fireEvent.click(screen.getByRole('button', { name: 'Lanzar búsqueda AUTO' }))
  expect(startRun).toHaveBeenCalledWith(expect.objectContaining({ taker_fee: 0.001 }))
})

it('vaciar AUTO y presupuesto LLM conserva el comportamiento anterior: cero', () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  const { unmount } = render(<ConfigPanel mode="auto" />)
  const fee = screen.getByLabelText('Taker fee AUTO')
  fireEvent.change(fee, { target: { value: '' } })
  expect(useGeneratorStore.getState().config.taker_fee).toBe(0)
  fireEvent.blur(fee)
  expect(fee).toHaveValue('0')
  unmount()
  render(<ConfigPanel mode="llm" />)
  const budget = screen.getByLabelText('MAX BUDGET USD')
  fireEvent.change(budget, { target: { value: '' } })
  expect(useGeneratorStore.getState().config.llm.max_budget_usd).toBe(0)
  fireEvent.blur(budget)
  expect(budget).toHaveValue('0')
})
