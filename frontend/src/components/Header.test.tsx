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
  it('uses readable text tokens for the wordmark and version', () => {
    render(<MemoryRouter><Header /></MemoryRouter>)
    expect(screen.getByText('RTB-Flow')).toHaveStyle({ color: 'var(--color-text)' })
    expect(screen.getByText('v1.0')).toHaveStyle({ color: 'var(--color-text-secondary)' })
  })

  it('uses Neural chrome for active and inactive navigation', () => {
    render(<MemoryRouter initialEntries={['/analysis']}><Header /></MemoryRouter>)
    const active = screen.getByRole('link', { name: 'AI' })
    const inactive = screen.getByRole('link', { name: 'GEN' })
    expect(active.style.getPropertyValue('--nav-border-color')).toBe('var(--color-primary)')
    expect(inactive.style.getPropertyValue('--nav-border-color')).toBe('transparent')
    expect(active).toHaveStyle({ color: 'var(--color-text)', background: 'var(--color-primary-wash)' })
    expect(inactive).toHaveStyle({ color: 'var(--color-text-secondary)' })
  })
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
