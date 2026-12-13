import { afterEach, describe, expect, it } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import CVDTable from './CVDTable'
import useStore from '../hooks/useStore'

const timeframes = ['5m', '15m', '1h', '4h', '1D']

afterEach(cleanup)

function renderReadings(value, direction, divergence, strength) {
  const orderflow = {}
  for (const tf of timeframes) {
    Object.assign(orderflow, {
      [`cvd_${tf}`]: value,
      [`delta_${tf}`]: value,
      [`cvd_change_${tf}`]: value,
      [`cvd_direction_${tf}`]: direction,
      [`cvd_divergence_${tf}`]: divergence,
      [`cvd_divergence_${tf}_strength`]: strength,
      [`cvd_divergence_${tf}_bars_ago`]: 3,
    })
  }
  useStore.setState({ indicators: { general: {}, depth: {}, orderflow } })
  render(<CVDTable />)
}

describe('CVDTable data colours', () => {
  it.each([
    [-5, 'FALLING', 'BEARISH', 'STRONG', '-5,00', 'rgb(239, 68, 68)', '↓ FALLING', 'BAJISTA ↓↓', 'rgb(239, 68, 68)'],
    [-5, 'FALLING', 'BEARISH', 'WEAK', '-5,00', 'rgb(239, 68, 68)', '↓ FALLING', 'BAJISTA ↓', 'var(--color-neutral)'],
    [5, 'RISING', 'BULLISH', 'STRONG', '+5,00', 'rgb(34, 197, 94)', '↑ RISING', 'ALCISTA ↑↑', 'rgb(34, 197, 94)'],
    [5, 'RISING', 'BULLISH', 'WEAK', '+5,00', 'rgb(34, 197, 94)', '↑ RISING', 'ALCISTA ↑', 'var(--color-neutral)'],
    [0, 'FLAT', null, null, '0,00', 'var(--color-neutral)', '→ FLAT', '—', null],
    [null, null, null, null, '—', 'var(--color-text-muted)', '→ —', '—', null],
  ])('renders %s / %s / %s / %s consistently across all timeframes', (value, direction, divergence, strength, formatted, color, directionText, divergenceText, noteColor) => {
    renderReadings(value, direction, divergence, strength)
    for (const tf of timeframes) {
      const row = screen.getByText(tf).parentElement
      const cells = row.children
      for (const index of [1, 3, 4]) {
        expect(cells[index].textContent).toBe(formatted)
        expect(cells[index].style.color).toBe(color)
        expect(cells[index].children).toHaveLength(0)
      }
      const dir = cells[5].firstElementChild
      const div = cells[6].firstElementChild
      expect(dir.textContent).toBe(directionText)
      expect(div.textContent).toBe(divergenceText)
      expect(dir.style.color).toBe(direction === 'FLAT' ? 'rgb(148, 163, 184)' : direction ? color : 'var(--color-text-muted)')
      expect(div.style.color).toBe(divergence ? color : 'var(--color-text-muted)')
      expect(dir.children).toHaveLength(0)
      expect(div.children).toHaveLength(0)
      const note = row.nextElementSibling
      if (noteColor) {
        expect(note.textContent).toBe(`Divergencia ${strength === 'STRONG' ? 'fuerte' : 'débil'} — hace 3 barras`)
        const reading = note.querySelector('span span')
        expect(reading.textContent).toBe('3 barras')
        expect(reading.style.color).toBe(noteColor)
        expect(reading.children).toHaveLength(0)
      } else {
        expect(note).toBeNull()
      }
    }
  })
})
