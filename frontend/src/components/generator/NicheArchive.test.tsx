import { act, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import NicheArchive from './NicheArchive'

afterEach(() => vi.unstubAllGlobals())

it('shows coverage and non-financial representatives with cell counts', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
    coverage_pct: 12.5,
    cells: [{ niche: ['orderflow_momentum', 'scalping', 'trend', 'partial'], trials: 3, eligible: 2,
              representative: { iteration: 1, strategy_id: 11 }, fresh_replay: [] }],
  }) }))
  render(<NicheArchive runId="run" />)
  expect(await screen.findByText('Mapa de nichos')).toBeInTheDocument()
  expect(screen.getByText(/12,5/)).toBeInTheDocument()
  expect(screen.getByTitle(/3 intentos.*2 elegibles/)).toBeInTheDocument()
  expect(screen.getByText(/no es aprobación/i)).toBeInTheDocument()
  const scroller = screen.getByRole('table').closest('.neural-niche-scroll')!
  expect(scroller).toHaveAttribute('role', 'region')
  expect(screen.getByRole('region', { name: 'Mapa de nichos' })).toContainElement(scroller)
  expect(scroller).toHaveAttribute('aria-label', 'Matriz del mapa de nichos')
  expect(scroller).toHaveAttribute('tabindex', '0')
  scroller.focus()
  expect(scroller).toHaveFocus()
})

it('ignores a stale response after changing runs', async () => {
  let finish: (value: any) => void = () => {}
  const old = new Promise(resolve => { finish = resolve })
  vi.stubGlobal('fetch', vi.fn((url: string) => url.includes('/old/') ? old : Promise.resolve({
    ok: true, json: async () => ({ coverage_pct: 20, cells: [] }),
  })))
  const view = render(<NicheArchive runId="old" />)
  view.rerender(<NicheArchive runId="new" />)
  expect(await screen.findByText(/20,0/)).toBeInTheDocument()
  await act(async () => { finish({ ok: true, json: async () => ({ coverage_pct: 90, cells: [] }) }); await old })
  expect(screen.queryByText(/90,0/)).not.toBeInTheDocument()
})

it('shows a muted note when the archive API does not respond', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 404 }))
  render(<NicheArchive runId="run" />)
  const note = await screen.findByRole('status')
  expect(note).toHaveTextContent('Mapa de nichos no disponible (la API no respondió)')
  expect(note).toHaveClass('gen-niche-note')
})

it('handles malformed archive data without crashing the run detail', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) }))
  render(<NicheArchive runId="run" />)
  expect(await screen.findByText('No se pudo cargar el mapa de nichos.')).toBeInTheDocument()
})
