import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import ConfigPanel from './ConfigPanel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('asocia todos los controles LLM con sus etiquetas visibles', () => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({}) })))
  const { container } = render(<ConfigPanel mode="llm" />)
  fireEvent.click(screen.getByLabelText('Exploración clásica experimental'))
  const controls = [...container.querySelectorAll('input, select, textarea')]
  expect(controls.length).toBeGreaterThan(20)
  const unlabelled = controls.filter((control) => {
    const labels = [...(control.labels || [])]
    const refs = (control.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean).map(id => document.getElementById(id))
    return ![...labels, ...refs].some(label => label?.textContent?.trim())
  })
  expect(unlabelled.map(el => el.outerHTML)).toEqual([])
})
