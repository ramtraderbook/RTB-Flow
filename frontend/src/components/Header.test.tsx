import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import Header from './Header'
import useUiStore from '../stores/uiStore'

const tradingControls = [
  'Cambiar a modo fijo',
  'Restablecer diseño',
  'Layout del dashboard',
  'Configuración de alertas',
]
const initialWorkspaceMode = useUiStore.getState().workspaceMode

afterEach(() => {
  cleanup()
  vi.unstubAllEnvs()
  useUiStore.setState({ workspaceMode: initialWorkspaceMode })
})

describe('Header layout', () => {
  it('hides the Trading controls in Lab even with dockable mode saved', () => {
    vi.stubEnv('VITE_APP_PROFILE', 'lab')
    useUiStore.setState({ workspaceMode: 'dockable' })
    render(<MemoryRouter initialEntries={['/analysis']}><Header /></MemoryRouter>)

    for (const name of tradingControls) {
      expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
    }
    expect(screen.getByRole('link', { name: 'AI' })).toBeInTheDocument()
  })

  it.each(['data', 'all'])('keeps the Trading controls in the %s profile', (profile) => {
    vi.stubEnv('VITE_APP_PROFILE', profile)
    useUiStore.setState({ workspaceMode: 'dockable' })
    render(<MemoryRouter><Header /></MemoryRouter>)

    for (const name of tradingControls) {
      expect(screen.getByRole('button', { name })).toBeInTheDocument()
    }
  })

  it('keeps the navigation scrollable independently of the market and controls', () => {
    render(<MemoryRouter><Header /></MemoryRouter>)
    const nav = screen.getByRole('navigation', { name: 'Principal' })
    expect(nav).toHaveClass('overflow-x-auto', 'min-w-0')
    expect(screen.getByRole('link', { name: 'CAMPAIGNS' })).toBeInTheDocument()
    expect(screen.getByText('BTCUSDT PERP').closest('[data-header-market]')).toHaveClass('shrink-0')
    expect(screen.getByText('RTB-Flow').parentElement).toHaveClass('shrink-0', 'whitespace-nowrap')
  })
})
