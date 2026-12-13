import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import ReplayApprovalPanel, { ReplayApprovalTable } from './ReplayApprovalPanel'
import { validateWithFreshReplay } from '../../utils/freshReplayValidation'
import { resetReplayValidations } from '../../utils/replayValidationStore'

vi.mock('../../utils/freshReplayValidation', async (importOriginal) => {
  const actual: any = await importOriginal()
  return { ...actual, validateWithFreshReplay: vi.fn() }
})

const REJECTED = {
  verdict: 'REJECTED' as const,
  date_from: '2026-03-01', date_to: '2026-03-31',
  checks: [
    { filter: 'has_trades', observed: 1234, required: 1, comparison: '>=' as const, passed: true },
    { filter: 'min_profit_factor', observed: 1.2345, required: 1, comparison: '>=' as const, passed: true },
    { filter: 'max_drawdown_pct', observed: 22.5, required: 15, comparison: '<=' as const, passed: false },
  ],
}
const APPROVED = { ...REJECTED, verdict: 'APPROVED' as const, checks: REJECTED.checks.map((c) => ({ ...c, passed: true })) }

describe('ReplayApprovalTable', () => {
  it('shows the verdict and one row per filter with observed vs required', () => {
    render(<ReplayApprovalTable approval={REJECTED} />)
    expect(screen.getByText('RECHAZADA · Replay completo')).toBeInTheDocument()
    expect(screen.getByText('2026-03-01 → 2026-03-31')).toBeInTheDocument()
    const row = screen.getByText('Drawdown máx. %').closest('tr') as HTMLElement
    expect(within(row).getByText('22,50')).toBeInTheDocument()
    expect(within(row).getByText('≤')).toBeInTheDocument()
    expect(within(row).getByText('15,00')).toBeInTheDocument()
    expect(within(row).getByText('✗ no cumple')).toBeInTheDocument()
  })
  it('formats numbers the European way and counts without decimals', () => {
    render(<ReplayApprovalTable approval={REJECTED} />)
    const trades = screen.getByText('Tiene operaciones').closest('tr') as HTMLElement
    expect(within(trades).getByText('1.234')).toBeInTheDocument()
    const pf = screen.getByText('Profit factor').closest('tr') as HTMLElement
    expect(within(pf).getByText('1,23')).toBeInTheDocument()
  })
  it.each([0, 2, null])('renders observed PF according to replay trade count %s', (count) => {
    const approval = { ...REJECTED, checks: [
      { filter: 'min_trades', observed: count, required: 1, comparison: '>=' as const, passed: false },
      { filter: 'min_profit_factor', observed: 0, required: 1, comparison: '>=' as const, passed: false },
    ] }
    render(<ReplayApprovalTable approval={approval} />)
    const cells = within(screen.getByText('Profit factor').closest('tr')!).getAllByRole('cell')
    expect(cells[1]).toHaveTextContent(count === 0 ? /^—$/ : /^0,00$/)
    if (count === 0) expect(within(cells[1]).getByTitle('sin trades')).toBeVisible()
    expect(cells[3]).toHaveTextContent(/^1,00$/)
  })
  it('renders an infinite profit factor as ∞', () => {
    const approval = { ...APPROVED, checks: [{ filter: 'min_profit_factor', observed: 1.7976931348623157e308, required: 1, comparison: '>=' as const, passed: true }] }
    render(<ReplayApprovalTable approval={approval} />)
    expect(screen.getByText('∞')).toBeInTheDocument()
  })
})

describe('ReplayApprovalPanel', () => {
  beforeEach(() => { localStorage.clear(); vi.mocked(validateWithFreshReplay).mockReset(); resetReplayValidations() })
  it('explains that a Cribado candidate is not approved yet', () => {
    render(<ReplayApprovalPanel strategyId={7} runId="run_1" />)
    expect(screen.getByText('Candidata · Cribado aprox. · aprobación requiere Replay completo')).toBeVisible()
    expect(screen.queryByText(/métricas son aproximadas/)).not.toBeInTheDocument()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Aprobación Replay' }))
    expect(screen.getByText(/candidata/)).toBeInTheDocument()
    expect(screen.getByText(/métricas son aproximadas/)).toBeInTheDocument()
    expect(screen.getByRole('tooltip')).toHaveTextContent('Esta estrategia es una candidata: pasó el Cribado, cuyas métricas son aproximadas. Solo queda aprobada si cumple tus filtros en un Replay Nautilus de toda la ventana (fills fieles).')
    expect(screen.getByRole('button', { name: 'Validar con Replay completo' })).toBeEnabled()
  })
  it('visibly reports denied browser storage without launching', async () => {
    const get = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => { throw new DOMException('denied', 'SecurityError') })
    try {
      render(<ReplayApprovalPanel strategyId={7} runId="run_1" />)
      expect(await screen.findByText(/storage/i)).toBeInTheDocument()
      expect(validateWithFreshReplay).not.toHaveBeenCalled()
    } finally { get.mockRestore() }
  })
  it('visibly warns about quota failure while keeping a single launch', async () => {
    const set = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('quota', 'QuotaExceededError') })
    let finish: (value: any) => void = () => {}
    vi.mocked(validateWithFreshReplay).mockImplementation(async (options: any) => {
      options.onLaunchContext({ dateFrom: '2026-01-01', dateTo: '2026-01-02', capital: 500, leverage: 5 })
      options.onPhase('running', 'fresh_1')
      return new Promise((resolve) => { finish = resolve })
    })
    try {
      render(<ReplayApprovalPanel strategyId={7} runId="run_1" />)
      const button = screen.getByRole('button', { name: 'Validar con Replay completo' })
      fireEvent.click(button)
      expect(await screen.findByText(/storage/i)).toBeInTheDocument()
      fireEvent.click(button)
      expect(validateWithFreshReplay).toHaveBeenCalledTimes(1)
      finish({ freshRunId: 'fresh_1', replayApproval: null })
    } finally { set.mockRestore() }
  })
  it('shows gate preparation and prevents duplicate validation', async () => {
    let finish: (value: any) => void = () => {}
    vi.mocked(validateWithFreshReplay).mockImplementation(async (options: any) => {
      options.onPhase('gates')
      return new Promise(resolve => { finish = resolve })
    })
    render(<ReplayApprovalPanel strategyId={7} runId="run_1" />)
    const button = screen.getByRole('button', { name: 'Validar con Replay completo' })
    fireEvent.click(button)
    expect(await screen.findByRole('status')).toHaveTextContent('Verificando fidelidad del motor')
    expect(button).toBeDisabled()
    fireEvent.click(button)
    expect(validateWithFreshReplay).toHaveBeenCalledTimes(1)
    finish({ freshRunId: 'fresh_1', replayApproval: APPROVED })
    expect(await screen.findByText('APROBADA · Replay completo')).toBeInTheDocument()
  })

  it('shows a stored verdict without launching anything', () => {
    render(<ReplayApprovalPanel strategyId={7} runId="run_1" initialApproval={APPROVED} />)
    expect(screen.getByText('APROBADA · Replay completo')).toBeInTheDocument()
    expect(validateWithFreshReplay).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: 'Validar de nuevo con Replay completo' })).toBeInTheDocument()
  })
  it('runs the replay, reports progress and shows the verdict it returns', async () => {
    let finish: (value: any) => void = () => {}
    vi.mocked(validateWithFreshReplay).mockImplementation(async (options: any) => { options.onPhase('running', 'fresh_1'); return new Promise((resolve) => { finish = resolve }) })
    const onValidated = vi.fn()
    render(<ReplayApprovalPanel strategyId={7} runId="run_1" onValidated={onValidated} />)
    fireEvent.click(screen.getByRole('button', { name: 'Validar con Replay completo' }))
    expect(await screen.findByRole('status')).toHaveTextContent(/Replay en curso.*run fresh_1/)
    expect(screen.getByRole('button', { name: 'Validar con Replay completo' })).toBeDisabled()
    expect(validateWithFreshReplay).toHaveBeenCalledWith(expect.objectContaining({ strategyId: 7, runId: 'run_1' }))
    finish({ freshRunId: 'fresh_1', replayApproval: REJECTED })
    expect(await screen.findByText('RECHAZADA · Replay completo')).toBeInTheDocument()
    await waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument())
    expect(onValidated).toHaveBeenCalledWith(REJECTED, 'fresh_1')
  })
  it('shows the error and stays retryable when validation fails', async () => {
    vi.mocked(validateWithFreshReplay).mockRejectedValue(new Error('Fresh replay failed: boom'))
    render(<ReplayApprovalPanel strategyId={7} runId="run_1" />)
    fireEvent.click(screen.getByRole('button', { name: 'Validar con Replay completo' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('No se pudo validar: Fresh replay failed: boom')
    expect(screen.getByRole('button', { name: 'Validar con Replay completo' })).toBeEnabled()
  })
  it('offers an explicit supersede action after an interrupted replay conflict', async () => {
    const error = Object.assign(new Error('Interrupted Replay naut_old may still be running'), { interruptedReplayId: 'naut_old' })
    vi.mocked(validateWithFreshReplay).mockRejectedValueOnce(error).mockResolvedValueOnce({ freshRunId: 'fresh_2', replayApproval: null })
    render(<ReplayApprovalPanel strategyId={7} runId="run_1" />)
    fireEvent.click(screen.getByRole('button', { name: 'Validar con Replay completo' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('naut_old')
    expect(validateWithFreshReplay).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: 'Relanzar de todos modos' }))
    await waitFor(() => expect(validateWithFreshReplay).toHaveBeenCalledWith(expect.objectContaining({ supersedeInterrupted: true })))
  })
  it('cannot validate without a persisted strategy', () => {
    render(<ReplayApprovalPanel strategyId={null} runId="run_1" />)
    expect(screen.getByRole('button', { name: 'Validar con Replay completo' })).toBeDisabled()
    expect(screen.getByText('Sin estrategia persistida para validar.')).toBeInTheDocument()
  })
})

describe('ReplayApprovalPanel across unmounts', () => {
  beforeEach(() => { localStorage.clear(); vi.mocked(validateWithFreshReplay).mockReset(); resetReplayValidations() })
  it('still shows the running Replay after remounting and never launches a second one', async () => {
    let finish: (value: any) => void = () => {}
    vi.mocked(validateWithFreshReplay).mockImplementation(async (options: any) => { options.onPhase('running', 'fresh_1'); return new Promise((resolve) => { finish = resolve }) })
    const first = render(<ReplayApprovalPanel strategyId={7} runId="run_1" />)
    fireEvent.click(screen.getByRole('button', { name: 'Validar con Replay completo' }))
    expect(await screen.findByRole('status')).toHaveTextContent(/run fresh_1/)
    first.unmount()
    render(<ReplayApprovalPanel strategyId={7} runId="run_1" />)
    expect(screen.getByRole('status')).toHaveTextContent(/Replay en curso.*run fresh_1/)
    const button = screen.getByRole('button', { name: 'Validar con Replay completo' })
    expect(button).toBeDisabled()
    fireEvent.click(button)
    expect(validateWithFreshReplay).toHaveBeenCalledTimes(1)
    finish({ freshRunId: 'fresh_1', replayApproval: APPROVED })
    expect(await screen.findByText('APROBADA · Replay completo')).toBeInTheDocument()
  })
  it('keeps the verdict of another strategy separate', async () => {
    vi.mocked(validateWithFreshReplay).mockResolvedValue({ freshRunId: 'fresh_1', replayApproval: REJECTED })
    const first = render(<ReplayApprovalPanel strategyId={7} runId="run_1" />)
    fireEvent.click(screen.getByRole('button', { name: 'Validar con Replay completo' }))
    expect(await screen.findByText('RECHAZADA · Replay completo')).toBeInTheDocument()
    first.unmount()
    render(<ReplayApprovalPanel strategyId={8} runId="run_1" />)
    expect(screen.queryByText('RECHAZADA · Replay completo')).not.toBeInTheDocument()
    fireEvent.focus(screen.getByRole('button', { name: 'Ayuda: Aprobación Replay' }))
    expect(screen.getByText(/candidata/)).toBeInTheDocument()
  })
  it('shows an association failure on reload without launching', async () => {
    localStorage.setItem('generator-replay:7', JSON.stringify({ strategyId: '7', owningRunId: 'gen1', replayRunId: 'naut_1', dateFrom: '2026-01-01', dateTo: '2026-01-02', capital: 500, leverage: 5 }))
    const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue({ ok: false, status: 404 } as Response)
    render(<ReplayApprovalPanel strategyId={7} runId="gen1" />)
    await waitFor(() => expect(screen.getByRole('alert').textContent).toMatch(/association/i))
    expect(fetchSpy).toHaveBeenCalledTimes(1)
    fetchSpy.mockRestore()
  })
})
