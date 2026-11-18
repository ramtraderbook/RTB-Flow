import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import AIAnalysisPanel from './AIAnalysisPanel'

vi.mock('../hooks/useAnalysis', () => ({ default: () => ({
  analysis: { evidence_blocks: [{ frontend_section: 'CVD', indicator: 'cvd', verifiable: true, value: 42 }] },
  history: [], models: [], userContext: '', generateAnalysis: vi.fn(),
}) }))
function Location() { const location = useLocation(); return <div data-testid="location">{location.pathname}{location.hash}</div> }
function show() {
  render(<MemoryRouter initialEntries={['/analysis']}><AIAnalysisPanel /><Location /></MemoryRouter>)
  fireEvent.click(screen.getByTitle('Historial de análisis'))
  fireEvent.click(screen.getByRole('button', { name: /Evidencia Trazable/ }))
}
afterEach(() => { cleanup(); vi.unstubAllEnvs() })

describe('evidence navigation by profile', () => {
  it('preserves the default trading panel navigation', () => {
    vi.stubEnv('VITE_APP_PROFILE', '')
    vi.stubEnv('VITE_DATA_UI_URL', 'http://127.0.0.1:5174')
    show()
    fireEvent.click(screen.getByRole('button', { name: /CVD/ }))
    expect(screen.getByTestId('location')).toHaveTextContent('/#panel-cvd')
  })
  it('links Lab evidence to the configured Data trading panel', () => {
    vi.stubEnv('VITE_APP_PROFILE', 'lab')
    vi.stubEnv('VITE_DATA_UI_URL', 'http://127.0.0.1:5174/')
    show()
    expect(screen.getByRole('link', { name: /CVD/ })).toHaveAttribute('href', 'http://127.0.0.1:5174/#panel-cvd')
  })
  it.each(['', 'javascript:alert(1)'])('shows non-link evidence and feedback without a usable Data URL: %s', (url) => {
    vi.stubEnv('VITE_APP_PROFILE', 'lab')
    vi.stubEnv('VITE_DATA_UI_URL', url)
    show()
    expect(screen.getByText('CVD')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /CVD/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /CVD/ })).toBeNull()
    expect(screen.getByText(/VITE_DATA_UI_URL/)).toBeInTheDocument()
  })
})
