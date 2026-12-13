import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import DecimalInput, { formatDecimal, parseDecimal } from './DecimalInput'

describe('decimales europeos', () => {
  it('interpreta coma y punto y presenta la precisión sin ceros forzados', () => {
    expect(parseDecimal('0,15')).toBe(0.15)
    expect(parseDecimal('0.15')).toBe(0.15)
    expect(formatDecimal(0.3)).toBe('0,3')
    expect(formatDecimal(0.00055)).toBe('0,00055')
    expect(parseDecimal('1,2,3')).toBeNull()
  })
  it('no envía texto inválido y conserva los límites y paso', () => {
    const onChange = vi.fn()
    render(<DecimalInput aria-label="Importe" value={0.3} min={0} max={1} step={0.1} onChange={onChange} />)
    const input = screen.getByLabelText('Importe')
    fireEvent.change(input, { target: { value: 'no válido' } })
    expect(onChange).not.toHaveBeenCalled()
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(input).toHaveAttribute('min', '0')
    expect(input).toHaveAttribute('max', '1')
    expect(input).toHaveAttribute('step', '0.1')
    fireEvent.change(input, { target: { value: '1,5' } })
    expect(onChange).not.toHaveBeenCalled()
    expect(input).toHaveAttribute('aria-invalid', 'true')
    fireEvent.change(input, { target: { value: '-0,1' } })
    expect(onChange).not.toHaveBeenCalled()
    fireEvent.change(input, { target: { value: '0,5' } })
    expect(onChange.mock.lastCall?.[0].target.value).toBe('0.5')
  })
})
