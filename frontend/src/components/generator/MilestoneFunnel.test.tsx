import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import MilestoneFunnel from './MilestoneFunnel'
import { useGeneratorStore } from '../../hooks/useGenerator'

const initial = useGeneratorStore.getState()
const data = { candidates: 0, stages: [{ stage: 'screening', entered: 2, rejected: 2 }], by_screening_rule: { min_trades: 2 } }
const ok = (value: unknown) => ({ ok: true, status: 200, json: async () => value }) as Response
beforeEach(() => useGeneratorStore.setState({ runId: 'm1', runType: 'milestone', status: 'completed' }))
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('shows milestone rules and retries errors without calling classic status or iterations', async () => {
  let calls = 0
  const fetcher = vi.fn(async (_url: string) => ++calls === 1 ? ({ ok: false, status: 503 } as Response) : ok(data))
  vi.stubGlobal('fetch', fetcher)
  render(<MilestoneFunnel />)
  expect(await screen.findByRole('alert')).toHaveTextContent('503')
  fireEvent.click(screen.getByRole('button', { name: 'Reintentar' }))
  expect(await screen.findByRole('region', { name: 'Embudo de iteraciones' })).toHaveTextContent('Mínimo de trades: 2')
  expect(fetcher.mock.calls.every(([url]) => String(url) === '/api/generator/llm/runs/m1/funnel')).toBe(true)
})

it('silently ignores 404 and ignores a late previous run response', async () => {
  let resolveOld!: (response: Response) => void
  const fetcher = vi.fn((url: string) => url.includes('/m1/') ? new Promise<Response>((resolve) => { resolveOld = resolve }) : Promise.resolve({ ok: false, status: 404 } as Response))
  vi.stubGlobal('fetch', fetcher)
  render(<MilestoneFunnel />)
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(1))
  useGeneratorStore.setState({ runId: 'm2' })
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(2))
  resolveOld(ok(data))
  await waitFor(() => expect(screen.queryByRole('region', { name: 'Embudo de iteraciones' })).not.toBeInTheDocument())
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})
