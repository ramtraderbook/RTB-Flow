import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, cleanup } from '@testing-library/react'
import useHotkeys from './useHotkeys'

function Harness({ bindings, enabled }) {
  useHotkeys(bindings, { enabled })
  return <input data-testid="field" />
}

function press(key, target = window) {
  const event = new KeyboardEvent('keydown', { key, bubbles: true, cancelable: true })
  target.dispatchEvent(event)
  return event
}

afterEach(cleanup)

describe('useHotkeys', () => {
  it('dispara el handler de la tecla registrada', () => {
    const fn = vi.fn()
    render(<Harness bindings={{ a: fn }} />)
    press('a')
    expect(fn).toHaveBeenCalledTimes(1)
  })

  it('ignora combinaciones con Ctrl/Cmd/Alt', () => {
    const fn = vi.fn()
    render(<Harness bindings={{ a: fn }} />)
    const event = new KeyboardEvent('keydown', { key: 'a', ctrlKey: true, bubbles: true })
    window.dispatchEvent(event)
    expect(fn).not.toHaveBeenCalled()
  })

  it('no dispara cuando el foco está en un input', () => {
    const fn = vi.fn()
    const { getByTestId } = render(<Harness bindings={{ a: fn }} />)
    press('a', getByTestId('field'))
    expect(fn).not.toHaveBeenCalled()
  })

  it('no registra listener cuando enabled es false', () => {
    const fn = vi.fn()
    render(<Harness bindings={{ a: fn }} enabled={false} />)
    press('a')
    expect(fn).not.toHaveBeenCalled()
  })

  it('previene el default en la tecla registrada (ej: Space)', () => {
    const fn = vi.fn()
    render(<Harness bindings={{ ' ': fn }} />)
    const event = press(' ')
    expect(fn).toHaveBeenCalledTimes(1)
    expect(event.defaultPrevented).toBe(true)
  })

  // M2 fix: a dnd-kit keyboard-drag reads Space/arrow keys on a panel's drag
  // handle — the global hotkey must not ALSO fire (e.g. Space toggling tape
  // pause while dnd-kit interprets it as pick-up/drop).
  it('no dispara cuando el target es (o está dentro de) un drag handle [data-drag-handle]', () => {
    const fn = vi.fn()
    function HarnessWithHandle({ bindings }) {
      useHotkeys(bindings)
      return (
        <button data-drag-handle="panel-dom">
          <span data-testid="handle-child">⠿</span>
        </button>
      )
    }
    const { getByTestId, container } = render(<HarnessWithHandle bindings={{ ' ': fn }} />)

    press(' ', container.querySelector('[data-drag-handle]'))
    expect(fn).not.toHaveBeenCalled()

    // A descendant of the handle (not the handle element itself) is also ignored.
    press(' ', getByTestId('handle-child'))
    expect(fn).not.toHaveBeenCalled()
  })

  // R1 fix (judgment-day round 3): the guard above only covered dnd-kit drag
  // handles — a Space press while focus sits on any OTHER normal interactive
  // control (e.g. the "⚙ Tablas" button) still fired the global hotkey AND
  // got its own `preventDefault()` applied to the button. Generalize the
  // guard to any interactive/focusable control.
  it('no dispara (ni previene el default) cuando el foco está en un botón normal', () => {
    const fn = vi.fn()
    function HarnessWithButton({ bindings }) {
      useHotkeys(bindings)
      return <button type="button">⚙ Tablas</button>
    }
    const { getByRole } = render(<HarnessWithButton bindings={{ ' ': fn }} />)
    const event = press(' ', getByRole('button'))
    expect(fn).not.toHaveBeenCalled()
    expect(event.defaultPrevented).toBe(false)
  })
})
