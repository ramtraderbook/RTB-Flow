import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import HelpPopover from './HelpPopover'

afterEach(() => { vi.useRealTimers() })

const setup = () => {
  render(<><HelpPopover label="Ayuda: Objetivos de fitness"><p>Texto <strong>importante</strong></p><ul><li>Elemento</li></ul></HelpPopover><button>Fuera</button></>)
  return screen.getByRole('button', { name: 'Ayuda: Objetivos de fitness' })
}

describe('HelpPopover', () => {
  it('opens on hover, links its unchanged content, and closes after the grace delay', () => {
    vi.useFakeTimers()
    const trigger = setup()
    expect(trigger.getAttribute('aria-describedby')).toBeNull()
    fireEvent.mouseEnter(trigger)
    const box = screen.getByRole('tooltip')
    expect(trigger.getAttribute('aria-describedby')).toBe(box.id)
    expect(box.innerHTML).toBe('<p>Texto <strong>importante</strong></p><ul><li>Elemento</li></ul>')
    fireEvent.mouseLeave(trigger)
    act(() => { vi.advanceTimersByTime(149) })
    expect(screen.getByRole('tooltip')).toBeTruthy()
    act(() => { vi.advanceTimersByTime(2) })
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(trigger.getAttribute('aria-describedby')).toBeNull()
  })

  it('keeps the box open when the pointer enters it', () => {
    vi.useFakeTimers()
    const trigger = setup()
    fireEvent.mouseEnter(trigger)
    fireEvent.mouseLeave(trigger)
    fireEvent.mouseEnter(screen.getByRole('tooltip'))
    act(() => { vi.advanceTimersByTime(200) })
    expect(screen.getByRole('tooltip')).toBeTruthy()
    fireEvent.mouseLeave(screen.getByRole('tooltip'))
    act(() => { vi.advanceTimersByTime(150) })
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('opens on focus, closes on blur and Escape without moving focus', () => {
    const trigger = setup()
    act(() => trigger.focus())
    expect(screen.getByRole('tooltip')).toBeTruthy()
    fireEvent.keyDown(trigger, { key: 'Escape' })
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(document.activeElement).toBe(trigger)
    fireEvent.blur(trigger)
    fireEvent.focus(trigger)
    expect(screen.getByRole('tooltip')).toBeTruthy()
    fireEvent.blur(trigger)
    expect(screen.queryByRole('tooltip')).toBeNull()
  })

  it('pins on click, remains after leave, and closes on second click or outside click', () => {
    vi.useFakeTimers()
    const trigger = setup()
    fireEvent.click(trigger)
    expect(trigger.getAttribute('aria-expanded')).toBe('true')
    fireEvent.mouseLeave(trigger)
    act(() => { vi.advanceTimersByTime(200) })
    expect(screen.getByRole('tooltip')).toBeTruthy()
    fireEvent.click(trigger)
    expect(screen.queryByRole('tooltip')).toBeNull()
    fireEvent.click(trigger)
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Fuera' }))
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(trigger.getAttribute('aria-expanded')).toBe('false')
  })

  it('flips above and clamps to the viewport', () => {
    const trigger = setup()
    vi.spyOn(trigger, 'getBoundingClientRect').mockReturnValue({ x: 1000, y: 740, left: 1000, right: 1024, top: 740, bottom: 764, width: 24, height: 24, toJSON: () => ({}) })
    const original = HTMLElement.prototype.getBoundingClientRect
    const spy = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
      if (this.getAttribute('role') === 'tooltip') return { x: 0, y: 0, left: 0, right: 340, top: 0, bottom: 100, width: 340, height: 100, toJSON: () => ({}) }
      return original.call(this)
    })
    fireEvent.mouseEnter(trigger)
    const box = screen.getByRole('tooltip')
    expect(box.style.top).toBe('632px')
    expect(box.style.left).toBe(`${window.innerWidth - 348}px`)
    spy.mockRestore()
  })

  it('closes other unpinned popovers while preserving pinned ones', () => {
    render(<><HelpPopover label="Uno">Primero</HelpPopover><HelpPopover label="Dos">Segundo</HelpPopover></>)
    const one = screen.getByRole('button', { name: 'Uno' })
    const two = screen.getByRole('button', { name: 'Dos' })
    fireEvent.mouseEnter(one)
    fireEvent.mouseEnter(two)
    expect(screen.queryByText('Primero')).toBeNull()
    fireEvent.click(two)
    fireEvent.mouseEnter(one)
    expect(screen.getByText('Primero')).toBeTruthy()
    expect(screen.getByText('Segundo')).toBeTruthy()
  })
})
