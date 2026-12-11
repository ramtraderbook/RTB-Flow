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
  expect(screen.getByText(/12,50/)).toBeInTheDocument()
  expect(screen.getByTitle(/3 intentos.*2 elegibles/)).toBeInTheDocument()
  expect(screen.getByText(/no es aprobación/i)).toBeInTheDocument()
})

it('ignores a stale response after changing runs', async () => {
  let finish: (value: any) => void = () => {}
  const old = new Promise(resolve => { finish = resolve })
  vi.stubGlobal('fetch', vi.fn((url: string) => url.includes('/old/') ? old : Promise.resolve({
    ok: true, json: async () => ({ coverage_pct: 20, cells: [] }),
  })))
  const view = render(<NicheArchive runId="old" />)
  view.rerender(<NicheArchive runId="new" />)
  expect(await screen.findByText(/20,00/)).toBeInTheDocument()
  await act(async () => { finish({ ok: true, json: async () => ({ coverage_pct: 90, cells: [] }) }); await old })
  expect(screen.queryByText(/90,00/)).not.toBeInTheDocument()
})

it('shows a muted note when the archive API does not respond', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 404 }))
  render(<NicheArchive runId="run" />)
  const note = await screen.findByRole('status')
  expect(note).toHaveTextContent('Mapa de nichos no disponible (la API no respondió)')
  expect(note).toHaveClass('gen-niche-note')
})

it('explains a historical archive with no recorded coverage instead of zero', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({ coverage_pct: null, cells: [], niche_universe_size: null }) }))
  render(<NicheArchive runId="hist" />)
  expect(await screen.findByText(/Sin cobertura de nichos registrada/)).toBeInTheDocument()
  expect(screen.getByText(/No es un cero/)).toBeInTheDocument()
  expect(screen.queryByText('Sin nichos registrados.')).not.toBeInTheDocument()
  expect(screen.queryByText(/\b0%/)).not.toBeInTheDocument()
  expect(screen.getByText(/aprox\. \(Cribado\)/)).toBeInTheDocument()
})

it('shows the archived universe as the coverage denominator and the classic lane', async () => {
  const fetcher = vi.fn(async () => ({ ok: true, json: async () => ({
    coverage_pct: 12.5, niche_universe_size: 8,
    cells: [{ niche: ['orderflow_momentum', 'scalping', 'trend', 'LONG', 'partial'], trials: 3, eligible: 1, representative: null }],
  }) }))
  vi.stubGlobal('fetch', fetcher)
  render(<NicheArchive runId="run" lane="classic" />)
  expect(await screen.findByText(/1 de 8/)).toBeInTheDocument()
  expect(screen.getByText(/Carril clásico/)).toBeInTheDocument()
  expect(screen.getByText(/aprox\. \(Cribado\)/)).toBeInTheDocument()
  expect(screen.queryByText(/Carril milestone/)).not.toBeInTheDocument()
  expect(fetcher.mock.calls.every(([url]) => String(url).endsWith('/archive'))).toBe(true)
})

it('does not invent a coverage fraction when the reported percent does not match the universe', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({
    coverage_pct: 50, niche_universe_size: 8,
    cells: [{ niche: ['orderflow_momentum', 'scalping', 'trend', 'partial'], trials: 1, eligible: 0, representative: null }],
  }) }))
  render(<NicheArchive runId="run" />)
  expect(await screen.findByText(/50,00/)).toBeInTheDocument()
  expect(screen.queryByText(/1 de 8/)).not.toBeInTheDocument()
  expect(screen.getByText(/no confirma/i)).toBeInTheDocument()
})

it('handles malformed archive data without crashing the run detail', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) }))
  render(<NicheArchive runId="run" />)
  expect(await screen.findByText('No se pudo cargar el mapa de nichos.')).toBeInTheDocument()
})
