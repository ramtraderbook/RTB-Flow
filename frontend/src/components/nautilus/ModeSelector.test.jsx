/**
 * Tests for ModeSelector — paper/testnet/real mode control with real-mode
 * hard guard (per specs/ui-operator-contract).
 *
 * Coverage:
 * - paper/testnet selection requires no CONFIRM input
 * - selecting real shows CONFIRM input and disables launch until exact match
 * - typed CONFIRM (case-sensitive) enables the launch action
 * - selecting real never triggers a POST to /api/nautilus/live/start with
 *   mode: "real" — instead surfaces CLI instructional copy
 * - switching from real back to paper/testnet clears CONFIRM input and
 *   danger styling
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import ModeSelector from './ModeSelector'

describe('ModeSelector', () => {
  beforeEach(() => {
    global.fetch = vi.fn()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('paper mode requires no CONFIRM input', () => {
    render(<ModeSelector />)
    expect(screen.queryByLabelText('CONFIRM')).not.toBeInTheDocument()
  })

  it('testnet mode requires no CONFIRM input', async () => {
    const user = userEvent.setup()
    render(<ModeSelector />)
    await user.click(screen.getByRole('button', { name: 'TESTNET' }))
    expect(screen.queryByLabelText('CONFIRM')).not.toBeInTheDocument()
  })

  it('selecting real shows a CONFIRM input and disables the launch action', async () => {
    const user = userEvent.setup()
    render(<ModeSelector />)
    await user.click(screen.getByRole('button', { name: 'REAL' }))
    expect(screen.getByLabelText('CONFIRM')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /CLI Launch Instructions/i })).toBeDisabled()
  })

  it('typing anything other than the exact string CONFIRM keeps the action disabled', async () => {
    const user = userEvent.setup()
    render(<ModeSelector />)
    await user.click(screen.getByRole('button', { name: 'REAL' }))
    await user.type(screen.getByLabelText('CONFIRM'), 'confirm')
    expect(screen.getByRole('button', { name: /CLI Launch Instructions/i })).toBeDisabled()
  })

  it('typed CONFIRM (case-sensitive) enables the launch action', async () => {
    const user = userEvent.setup()
    render(<ModeSelector />)
    await user.click(screen.getByRole('button', { name: 'REAL' }))
    await user.type(screen.getByLabelText('CONFIRM'), 'CONFIRM')
    expect(screen.getByRole('button', { name: /CLI Launch Instructions/i })).not.toBeDisabled()
  })

  it('never triggers a POST to /start with mode: "real" and instead shows CLI instructions', async () => {
    const user = userEvent.setup()
    const onLaunch = vi.fn()
    render(<ModeSelector onLaunch={onLaunch} />)
    await user.click(screen.getByRole('button', { name: 'REAL' }))
    await user.type(screen.getByLabelText('CONFIRM'), 'CONFIRM')
    await user.click(screen.getByRole('button', { name: /CLI Launch Instructions/i }))

    expect(global.fetch).not.toHaveBeenCalled()
    expect(onLaunch).not.toHaveBeenCalled()
    expect(screen.getByTestId('mainnet-cli-instructions')).toBeInTheDocument()
  })

  it('paper/testnet launch calls onLaunch with the selected mode, never fetch directly', async () => {
    const user = userEvent.setup()
    const onLaunch = vi.fn()
    render(<ModeSelector onLaunch={onLaunch} />)
    await user.click(screen.getByRole('button', { name: 'TESTNET' }))
    await user.click(screen.getByRole('button', { name: 'Launch' }))

    expect(onLaunch).toHaveBeenCalledWith('testnet')
    expect(global.fetch).not.toHaveBeenCalled()
  })

  it('switching from real back to paper clears the CONFIRM input and danger styling', async () => {
    const user = userEvent.setup()
    render(<ModeSelector />)
    await user.click(screen.getByRole('button', { name: 'REAL' }))
    await user.type(screen.getByLabelText('CONFIRM'), 'CONFIRM')
    expect(screen.getByLabelText('CONFIRM')).toHaveValue('CONFIRM')

    await user.click(screen.getByRole('button', { name: 'PAPER' }))
    expect(screen.queryByLabelText('CONFIRM')).not.toBeInTheDocument()

    // Re-select real: CONFIRM input must be cleared, not remembering old value
    await user.click(screen.getByRole('button', { name: 'REAL' }))
    expect(screen.getByLabelText('CONFIRM')).toHaveValue('')
  })

  it('applies distinct danger styling when real is selected vs neutral paper/testnet styling', async () => {
    const user = userEvent.setup()
    const { container } = render(<ModeSelector />)
    const group = screen.getByRole('group', { name: /execution mode selector/i })
    const neutralBackground = group.style.background

    await user.click(screen.getByRole('button', { name: 'REAL' }))
    expect(group.style.background).not.toBe(neutralBackground)
    expect(group.style.background).toBe('rgb(69, 10, 10)') // #450a0a danger bg
  })
})
