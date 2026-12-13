import { it, expect, vi, afterEach } from 'vitest'
import { render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import CampaignReportPage from './CampaignReportPage'
import { reportUrl } from '../components/campaign/reportUrl'

afterEach(() => vi.unstubAllGlobals())

it('preserves literal percent-slash evaluation identities', async () => {
  const fetcher = vi.fn(() => new Promise(() => {}))
  vi.stubGlobal('fetch', fetcher)
  render(<MemoryRouter initialEntries={[reportUrl('camp%2Fraw', 'cand%2Fraw')]}>
    <Routes><Route path="/campaigns/:campaignId/candidates/:candidateId/report"
      element={<CampaignReportPage />} /></Routes>
  </MemoryRouter>)
  await waitFor(() => expect(fetcher).toHaveBeenCalledTimes(5))
  expect(fetcher.mock.calls.map(([url]) => new URL(url).pathname)).toEqual(
    ['stress-details', 'performance', 'report', 'run-report', 'transitions'].map(endpoint =>
      `/api/campaigns/camp%252Fraw/candidates/cand%252Fraw/${endpoint}`))
  expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Informe de cand%2Fraw')
})
