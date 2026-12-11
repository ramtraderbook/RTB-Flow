import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import GeneratorPage from './GeneratorPage'
import { useGeneratorStore } from '../hooks/useGenerator'

const initial = useGeneratorStore.getState()
const ok = (data: unknown) => ({ ok: true, status: 200, json: async () => data }) as Response
const funnel = { attempts: 3, in_progress: 0, skipped: 0, unclassified: 0, candidates: 0,
  stages: [{ stage: 'screening', entered: 3, rejected: 3 }],
  by_rejection_layer: {}, by_screening_rule: { min_trades: 3 } }

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => ok(String(url).endsWith('/funnel') ? funnel
    : String(url).includes('/llm/milestones/') ? { state: 'COMPLETED_NO_VALIDATED_CANDIDATE', shortlist: [] } : [])))
})
afterEach(() => { vi.unstubAllGlobals(); useGeneratorStore.setState(initial, true) })

it('explains a web-launched milestone run with the funnel, without classic run endpoints', async () => {
  useGeneratorStore.setState({ ...initial, runId: 'llm_m1', runType: 'milestone', status: 'completed',
    results: [], allResults: [], llmTopResults: [] }, true)
  render(<MemoryRouter initialEntries={['/?tab=live']}><GeneratorPage /></MemoryRouter>)
  const section = await screen.findByRole('region', { name: 'Embudo de iteraciones' })
  expect(section).toHaveTextContent('Mínimo de trades: 3')
  const urls = vi.mocked(fetch).mock.calls.map(([url]) => String(url))
  expect(urls).toContain('/api/generator/llm/runs/llm_m1/funnel')
  expect(urls.some((url) => /\/llm\/runs\/llm_m1\/(iterations|status)/.test(url))).toBe(false)
})
