import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import CampaignList from './CampaignList'
import CandidateList from './CandidateList'
import CampaignActionsPanel from './CampaignActionsPanel'
import CampaignPage from '../../pages/CampaignPage'

const ok = data => ({ ok: true, status: 200, json: async () => data })
const selected = { campaign_id: 'c', candidate_id: 'a', state: 'MINTED', configurations: [{ config_id: 'cfg', yaml_sha256: 'sha' }] }
const library = [{ strategy_id: 'strategy', versions: [{ yaml_sha256: 'sha', configurations: [{ config_id: 'cfg' }] }] }]
function mockFetch() {
  vi.stubGlobal('fetch', vi.fn(async (url, options) => {
    const path = new URL(url, 'http://localhost').pathname
    if (options?.method === 'POST') return ok(path.endsWith('/run') ? { job_id: 'j' } : path.endsWith('/preflight') ? { ok: true, items: [] } : {})
    if (path.endsWith('/library')) return ok(library)
    if (path.endsWith('/funnel')) return ok({ funnel: null, members: [], attempts: [], discards: [] })
    if (path.endsWith('/jobs/j')) return ok({ job_id: 'j', status: 'done', exit_code: 0 })
    if (path.endsWith('/report')) return ok({ campaign_id: 'c', candidate_id: 'a', current_state: 'MINTED', stages: [] })
    if (path.endsWith('/run-report')) return ok({ campaign_id: 'c', candidate_id: 'a', oos_status: 'reserved', in_sample_metrics: null })
    return ok([])
  }))
}
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks() })
const posts = () => fetch.mock.calls.filter(([, opts]) => opts?.method === 'POST')
const sent = i => JSON.parse(posts()[i][1].body)
function fillRun() { for (const [label,value] of [['Staging root','results/staging'],['Examples','results/examples'],['Smoke desde','2026-01-01'],['Smoke hasta','2026-01-02']]) fireEvent.change(screen.getByLabelText(label), {target:{value}}) }

describe('operational contracts', () => {
  it('keyboard selects campaign and candidate with Enter and Space', async () => {
    const select = vi.fn(), user = userEvent.setup()
    const c = { campaign_id: 'c', symbol: 'BTC', is_from: 'a', is_to: 'b', status: 'ACTIVE', created_at_ms: 1 }
    const a = { candidate_id: 'a', campaign_id: 'c', state: 'MINTED', yaml_path: 'x', created_at_ms: 1, updated_at_ms: 1 }
    render(<><CampaignList state={{data:[c], loading:false, error:null}} selectedCampaignId={null} onSelect={select}/><CandidateList state={{data:[a], loading:false, error:null}} selectedCandidateId={null} onSelect={select}/></>)
    await user.tab(); expect(screen.getAllByRole('option')[0]).toHaveFocus(); await user.keyboard('{Enter}'); await user.tab(); expect(screen.getAllByRole('option')[1]).toHaveFocus(); await user.keyboard(' ')
    expect(select.mock.calls).toEqual([['c'], ['a']])
  })
  it('sends all exact mutation payloads, validates object JSON, and does not persist the token', async () => {
    mockFetch(); const user = userEvent.setup(); const local = vi.spyOn(Storage.prototype, 'setItem'); const refresh = vi.fn()
    render(<CampaignActionsPanel selected={selected} onRefresh={refresh}/>)
    await screen.findByRole('option', {name:/strategy/})
    await user.type(screen.getByLabelText('Nueva campaña'), 'new')
    await user.type(screen.getByLabelText('Nuevo candidato / variante'), 'v')
    await user.click(screen.getByRole('button', {name:'Crear campaña'}))
    await waitFor(() => expect(posts()).toHaveLength(1))
    expect(posts()[0][1].headers).not.toHaveProperty('X-RTB-Live-Token')
    expect(sent(0)).toEqual({ config_id:'cfg', campaign_id:'new', candidate_id:'v' })
    await user.type(screen.getByLabelText(/Token de operador/), 'secret')
    await user.click(screen.getByRole('button',{name:'Agregar variante'})); await waitFor(() => expect(posts()).toHaveLength(2))
    expect(posts()[1][1].headers['X-RTB-Live-Token']).toBe('secret'); expect(sent(1)).toEqual({config_id:'cfg',candidate_id:'v'})
    const params = screen.getByLabelText('Parámetros JSON'); fireEvent.change(params,{target:{value:'[]'}})
    await user.click(screen.getByRole('button',{name:'Aprobar parámetros'})); expect(await screen.findByRole('alert')).toHaveTextContent('objeto JSON'); expect(posts()).toHaveLength(2)
    fireEvent.change(params,{target:{value:'{"x":2}'}}); await user.click(screen.getByRole('button',{name:'Aprobar parámetros'})); await waitFor(() => expect(posts()).toHaveLength(3))
    expect(sent(2)).toEqual({config_id:'cfg',params:{x:2},expected_yaml_sha256:'sha'})
    await user.selectOptions(screen.getByLabelText('Etapa preflight'),'replay'); await user.click(screen.getByRole('button',{name:'Preflight'})); await waitFor(() => expect(posts()).toHaveLength(4)); expect(sent(3)).toEqual({stage:'replay'})
    fireEvent.change(screen.getByLabelText('Staging root'),{target:{value:'results/staging'}}); fireEvent.change(screen.getByLabelText('Examples'),{target:{value:'results/examples'}}); fireEvent.change(screen.getByLabelText('Smoke desde'),{target:{value:'2026-01-01'}}); fireEvent.change(screen.getByLabelText('Smoke hasta'),{target:{value:'2026-01-02'}})
    await user.click(screen.getByRole('button',{name:'Ejecutar / reanudar'})); await waitFor(() => expect(posts()).toHaveLength(5)); expect(sent(4)).toEqual({max_steps:1,run_timeout_s:3600,cleanup_timeout_s:60,staging_root:'results/staging',examples:'results/examples',smoke_from:'2026-01-01',smoke_to:'2026-01-02',actor:'web-operator'})
    await user.click(screen.getByRole('button',{name:'Abrir funnel'})); await waitFor(() => expect(posts()).toHaveLength(6)); expect(sent(5)).toEqual({k:2})
    await user.click(screen.getByRole('button',{name:'Congelar funnel'})); await waitFor(() => expect(posts()).toHaveLength(7)); expect(sent(6)).toEqual({})
    await user.type(screen.getByLabelText('Motivo de descarte'),'motivo'); await user.click(screen.getByRole('button',{name:'Descartar candidato'})); await waitFor(() => expect(posts()).toHaveLength(8)); expect(sent(7)).toEqual({candidate_id:'a',reason:'motivo'})
    expect(posts().map(([url]) => new URL(url,'http://localhost').pathname)).toEqual(['/api/campaigns/actions/create','/api/campaigns/c/variants','/api/campaigns/c/candidates/a/approve-parameters','/api/campaigns/c/candidates/a/preflight','/api/campaigns/c/candidates/a/run','/api/campaigns/c/funnel/open','/api/campaigns/c/funnel/freeze','/api/campaigns/c/funnel/discard'])
    for (const [, options] of posts()) {
      expect(options.headers['X-RTB-Campaign-Action']).toBe('1')
      expect(options.headers['Content-Type']).toBe('application/json')
      expect(JSON.parse(options.body)).toBeTruthy()
    }
    expect(local).not.toHaveBeenCalled()
  })
  it('sends optional sensitivity values with CLI names and rejects non-finite values', async () => {
    mockFetch(); render(<CampaignActionsPanel selected={selected} onRefresh={vi.fn()}/>); await screen.findByRole('option',{name:/strategy/})
    fillRun()
    fireEvent.change(screen.getByLabelText('Umbral mínimo DSR'), {target:{value:'0.75'}})
    fireEvent.change(screen.getByLabelText('Número de ensayos de sensibilidad'), {target:{value:'12'}})
    fireEvent.click(screen.getByRole('button',{name:'Ejecutar / reanudar'}))
    await waitFor(() => expect(posts()).toHaveLength(1))
    expect(sent(0)).toMatchObject({dsr_min:0.75,sensitivity_n_trials:12})
    await waitFor(() => expect(screen.getByRole('button',{name:'Ejecutar / reanudar'})).toBeEnabled())
    fireEvent.change(screen.getByLabelText('Umbral mínimo DSR'), {target:{value:'1e999'}})
    fireEvent.click(screen.getByRole('button',{name:'Ejecutar / reanudar'}))
    expect(await screen.findByRole('alert')).toHaveTextContent(/finito/i)
    expect(posts()).toHaveLength(1)
  })
  it('sends producer roots and WFO threshold', async () => {
    mockFetch(); render(<CampaignActionsPanel selected={selected} onRefresh={vi.fn()}/>); fillRun()
    fireEvent.change(screen.getByLabelText('Latency results root'), {target:{value:'latency_stress'}})
    fireEvent.change(screen.getByLabelText('Scenarios results root'), {target:{value:'scenarios'}})
    fireEvent.change(screen.getByLabelText('Concentración máxima WFO'), {target:{value:'0.65'}})
    fireEvent.click(screen.getByRole('button',{name:'Ejecutar / reanudar'}))
    await waitFor(() => expect(posts()).toHaveLength(1))
    expect(sent(0)).toMatchObject({latency_results_root:'latency_stress',scenarios_results_root:'scenarios',wfo_max_fold_profit_share:0.65})
  })
  it.each([401,403,409,422])('shows error %i and detail', async status => {
    mockFetch(); fetch.mockImplementation(async (url, opts) => opts?.method === 'POST' ? {ok:false,status,json:async()=>({detail:'denied'})} : ok(new URL(url,'http://localhost').pathname.endsWith('/library') ? library : []))
    render(<CampaignActionsPanel selected={null} onRefresh={vi.fn()}/>); await screen.findByRole('option',{name:/strategy/})
    fireEvent.change(screen.getByLabelText('Configuración'),{target:{value:'cfg'}}); fireEvent.change(screen.getByLabelText('Nueva campaña'),{target:{value:'c'}}); fireEvent.change(screen.getByLabelText('Nuevo candidato / variante'),{target:{value:'a'}})
    fireEvent.click(screen.getByRole('button',{name:'Crear campaña'})); expect(await screen.findByRole('alert')).toHaveTextContent(`${status}: denied`)
  })
  it('rejects missing or reversed smoke dates before sending and displays backend 422 detail', async () => {
    mockFetch(); const base = fetch.getMockImplementation(); fetch.mockImplementation((url,opts) => opts?.method === 'POST' ? Promise.resolve({ok:false,status:422,json:async()=>({detail:'staging_root inválido'})}) : base(url,opts))
    render(<CampaignActionsPanel selected={selected} onRefresh={vi.fn()}/>); await screen.findByRole('option',{name:/strategy/})
    fireEvent.click(screen.getByRole('button',{name:'Ejecutar / reanudar'})); expect(await screen.findByRole('alert')).toHaveTextContent(/requerid/i); expect(posts()).toHaveLength(0)
    await waitFor(() => expect(screen.getByRole('button',{name:'Ejecutar / reanudar'})).toBeEnabled())
    fireEvent.change(screen.getByLabelText('Staging root'),{target:{value:'x'}}); fireEvent.change(screen.getByLabelText('Examples'),{target:{value:'y'}}); fireEvent.change(screen.getByLabelText('Smoke desde'),{target:{value:'2026-02-02'}}); fireEvent.change(screen.getByLabelText('Smoke hasta'),{target:{value:'2026-02-01'}})
    fireEvent.click(screen.getByRole('button',{name:'Ejecutar / reanudar'})); expect(await screen.findByRole('alert')).toHaveTextContent(/fecha/i); expect(posts()).toHaveLength(0); await waitFor(() => expect(screen.getByRole('button',{name:'Ejecutar / reanudar'})).toBeEnabled())
    fireEvent.change(screen.getByLabelText('Smoke hasta'),{target:{value:'2026-02-02'}}); fireEvent.click(screen.getByRole('button',{name:'Ejecutar / reanudar'})); expect(await screen.findByRole('alert')).toHaveTextContent('422: staging_root inválido'); expect(posts()).toHaveLength(1)
    expect(screen.getByText(/server results root/i)).toBeInTheDocument()
  })
  it.each([[0, 'OK'], [2, 'rechazado'], [3, 'ocupado'], [4, 'preflight bloqueado']])('explains terminal exit %i', async (code, message) => {
    mockFetch(); const base = fetch.getMockImplementation(); fetch.mockImplementation((url,opts) => String(url).endsWith('/jobs/j') ? Promise.resolve(ok({job_id:'j',status:code === 0 ? 'done' : 'error',exit_code:code})) : base(url,opts))
    render(<CampaignActionsPanel selected={selected} onRefresh={vi.fn()}/>); await screen.findByRole('option',{name:/strategy/}); fillRun(); fireEvent.click(screen.getByRole('button',{name:'Ejecutar / reanudar'}))
    expect(await screen.findByText(new RegExp(`exit ${code}`))).toHaveTextContent(message)
  })
  it.each([
    ['error', 4, { status: 'BLOCKED', error: 'preflight issue' }],
    ['error', 3, { status: 'BLOCKED', error: 'busy' }],
    ['timeout', null, { status: 'BLOCKED', error: 'timed out' }],
    ['done', 0, { status: 'AWAITING_APPROVAL' }],
  ])('stops polling %s exit %s, displays result and enables resume', async (status, exit_code, result) => {
    mockFetch(); let calls = 0; const base = fetch.getMockImplementation()
    fetch.mockImplementation((url, opts) => String(url).endsWith('/jobs/j') ? (calls++, Promise.resolve(ok({job_id:'j', status, exit_code, result}))) : base(url, opts))
    const refresh = vi.fn(); render(<CampaignActionsPanel selected={selected} onRefresh={refresh}/>); await screen.findByRole('option',{name:/strategy/})
    fillRun(); vi.useFakeTimers(); fireEvent.click(screen.getByRole('button',{name:'Ejecutar / reanudar'}))
    await act(async () => { await vi.advanceTimersByTimeAsync(0) })
    expect(screen.getByRole('button',{name:'Ejecutar / reanudar'})).toBeEnabled()
    expect(screen.getByRole('status')).toHaveTextContent(result.status)
    if (result.error) expect(screen.getByRole('status')).not.toHaveTextContent(result.error)
    expect(refresh).toHaveBeenCalled()
    await act(async () => { await vi.advanceTimersByTimeAsync(4000) }); expect(calls).toBe(1)
  })
  it('shows optimized configuration and fixed next action without diagnostics', async () => {
    mockFetch(); const base = fetch.getMockImplementation(); const config = 'a'.repeat(64)
    fetch.mockImplementation((url, opts) => String(url).endsWith('/jobs/j') ? Promise.resolve(ok({job_id:'j', status:'done', exit_code:0, result:{status:'OPTIMIZED', config_id:config, next_action:'rerun_with_config', error:'C:/secret'}})) : base(url, opts))
    render(<CampaignActionsPanel selected={selected} onRefresh={vi.fn()}/>); await screen.findByRole('option',{name:/strategy/})
    fillRun(); fireEvent.click(screen.getByRole('button',{name:'Ejecutar / reanudar'}))
    const detail = await screen.findByRole('status')
    expect(detail).toHaveTextContent('OPTIMIZED'); expect(detail).toHaveTextContent(config)
    expect(detail).toHaveTextContent('Reanudar con la configuración optimizada')
    expect(detail).not.toHaveTextContent('C:/secret')
  })
  it('polls every two seconds and stops at terminal status with refresh', async () => {
    mockFetch(); let calls = 0; const base = fetch.getMockImplementation(); fetch.mockImplementation((url,opts) => String(url).endsWith('/jobs/j') ? Promise.resolve(ok({job_id:'j',status:++calls === 1 ? 'running' : 'error',exit_code:calls === 1 ? null : 3})) : base(url,opts))
    const refresh = vi.fn(); render(<CampaignActionsPanel selected={selected} onRefresh={refresh}/>); await screen.findByRole('option',{name:/strategy/})
    fillRun(); vi.useFakeTimers(); fireEvent.click(screen.getByRole('button',{name:'Ejecutar / reanudar'})); await act(async () => { await Promise.resolve(); await Promise.resolve(); await Promise.resolve() })
    expect(calls).toBe(1); const before = refresh.mock.calls.length
    await act(async () => { await vi.advanceTimersByTimeAsync(1999) }); expect(calls).toBe(1)
    await act(async () => { await vi.advanceTimersByTimeAsync(1) }); expect(calls).toBe(2); expect(refresh.mock.calls.length).toBeGreaterThan(before)
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) }); expect(calls).toBe(2)
    expect(screen.getByText(/exit 3/)).toHaveTextContent('ocupado')
  })
  it('keeps filters and selection and pauses refresh for unsaved search', async () => {
    mockFetch(); const base = fetch.getMockImplementation(); fetch.mockImplementation((url,opts) => String(url).includes('/page?') ? Promise.resolve(ok({items:[{...selected,latest_gate:null}],page:1,page_size:25,total:1,total_pages:1})) : base(url,opts))
    render(<CampaignPage/>); await screen.findByText('a'); fireEvent.click(screen.getByRole('button',{name:'Ver evidencia de a'})); fireEvent.click(screen.getByRole('button',{name:'Consola operativa'})); await screen.findByRole('option',{name:/strategy/})
    fireEvent.change(screen.getByRole('searchbox'),{target:{value:'draft'}}); vi.useFakeTimers(); const before = fetch.mock.calls.length
    await act(async()=>{await vi.advanceTimersByTimeAsync(15000)}); expect(fetch.mock.calls.length).toBe(before); expect(screen.getByRole('searchbox')).toHaveValue('draft'); expect(screen.getByText(/Seleccionado: c \/ a/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button',{name:'Buscar'})); await act(async()=>{await Promise.resolve()}); const resumed = fetch.mock.calls.length
    await act(async()=>{await vi.advanceTimersByTimeAsync(15000)})
    expect(fetch.mock.calls.length).toBeGreaterThan(resumed); expect(screen.getByRole('searchbox')).toHaveValue('draft'); expect(screen.getByText(/Seleccionado: c \/ a/)).toBeInTheDocument()
    expect(fetch.mock.calls.filter(([url]) => String(url).includes('/page?')).at(-1)[0]).toContain('q=draft')
  })
})
