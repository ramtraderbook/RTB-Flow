import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import CampaignActionsPanel from './CampaignActionsPanel'

const selected = { campaign_id: 'c', candidate_id: 'a', state: 'APPROVED_FOR_PAPER' }
const ok = data => ({ ok: true, status: 200, json: async () => data })
const records = [{ evidence_id: 'e', kind: 'paper', session_id: 'session-1', ingested_at_ms: 1700000000000, snapshot_sha256: 'abcdef1234567890' }]
function setup(result = null) {
  vi.stubGlobal('fetch', vi.fn(async (url, opts) => {
    const path = new URL(url, 'http://localhost').pathname
    if (opts?.method === 'POST') return ok(path.endsWith('/run') ? { job_id: 'j' } : {})
    if (path.endsWith('/evidence')) return ok(records)
    if (path.endsWith('/jobs/j')) return ok({ job_id: 'j', status: 'done', exit_code: 0, result })
    if (path.endsWith('/funnel')) return ok({ funnel: null, members: [], attempts: [], discards: [] })
    return ok([])
  }))
  return render(<CampaignActionsPanel selected={selected} onRefresh={vi.fn()} />)
}
const posts = () => fetch.mock.calls.filter(([, opts]) => opts?.method === 'POST')
function run() {
  for (const [label, value] of [['Staging root','results/staging'],['Examples','results/examples'],['Smoke desde','2026-01-01'],['Smoke hasta','2026-01-02']]) fireEvent.change(screen.getByLabelText(label), { target: { value } })
  fireEvent.click(screen.getByRole('button', { name: 'Ejecutar / reanudar' }))
}
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks() })
describe('post-paper evidence', () => {
  it('does not offer superseded evidence when its replacement digest is invalid', async () => {
    records.push({evidence_id:'unsafe-id',kind:'paper',session_id:'superseded-session',ingested_at_ms:1,snapshot_sha256:null,superseded_by:null,superseded:true})
    try {
      setup()
      expect(await screen.findByText(/superseded-session/, {selector:'li'})).toHaveTextContent('Reemplazada')
      expect(screen.queryByRole('option', {name:/superseded-session/})).not.toBeInTheDocument()
    } finally { records.pop() }
  })
  it('renders evidence with unavailable digests', async () => {
    records.push({ evidence_id: null, kind: 'paper', session_id: 'session.null', ingested_at_ms: 1700000000000, snapshot_sha256: null })
    try {
      setup()
      expect(await screen.findByText(/session.null/, { selector: 'li' })).toBeInTheDocument()
    } finally { records.pop() }
  })
  it('lists evidence and requires replay for paper; sends exact authenticated payload', async () => {
    setup(); expect(await screen.findByText(/session-1/, {selector: 'li'})).toHaveTextContent('abcdef12')
    expect(screen.getByText(/session-1/, {selector: 'li'})).toHaveTextContent('paper')
    fireEvent.change(screen.getByLabelText('Directorio de sesión'), { target: { value: 'logs/sessions/s' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ingerir evidencia' }))
    expect(posts()).toHaveLength(0)
    fireEvent.change(screen.getByLabelText('Directorio de replay'), { target: { value: 'results/r' } })
    fireEvent.change(screen.getByLabelText(/Token de operador/), { target: { value: 'secret' } })
    fireEvent.click(screen.getByRole('button', { name: 'Ingerir evidencia' }))
    await waitFor(() => expect(posts()).toHaveLength(1))
    expect(new URL(posts()[0][0], 'http://localhost').pathname).toBe('/api/campaigns/c/candidates/a/evidence')
    expect(posts()[0][1].headers).toEqual({ 'Content-Type': 'application/json', 'X-RTB-Campaign-Action': '1', 'X-RTB-Live-Token': 'secret' })
    expect(JSON.parse(posts()[0][1].body)).toEqual({kind:'paper',session_dir:'logs/sessions/s',replay_dir:'results/r'})
  })
  it('shows active and superseded evidence and replaces active with a required reason', async () => {
    records.push({evidence_id:'old-id-123456',kind:'paper',session_id:'old',ingested_at_ms:1700000000000,snapshot_sha256:'abcdef1234567890',superseded_by:'e'})
    try {
      setup(); expect(await screen.findByText(/session-1/, {selector: 'li'})).toHaveTextContent('Activa')
      expect(screen.getByText(/old/)).toHaveTextContent('Reemplazada')
      expect(screen.getByText(/old/)).toHaveTextContent('old-id-1')
      fireEvent.change(screen.getByLabelText('Directorio de sesión'), {target:{value:'s'}})
      fireEvent.change(screen.getByLabelText('Directorio de replay'), {target:{value:'r'}})
      fireEvent.change(screen.getByLabelText('Reemplazar evidencia activa'), {target:{value:'e'}})
      expect(screen.getByRole('button',{name:'Ingerir evidencia'})).toBeDisabled()
      fireEvent.change(screen.getByLabelText('Motivo del reemplazo'), {target:{value:'corrección'}})
      fireEvent.click(screen.getByRole('button',{name:'Ingerir evidencia'}))
      await waitFor(() => expect(posts()).toHaveLength(1))
      expect(JSON.parse(posts()[0][1].body)).toEqual({kind:'paper',session_dir:'s',replay_dir:'r',supersede:'e',supersede_reason:'corrección'})
    } finally { records.pop() }
  })
  it('sends testnet without replay and shows 409 reason', async () => {
    setup(); const base = fetch.getMockImplementation(); fetch.mockImplementation((url, opts) => opts?.method === 'POST' ? Promise.resolve({ok:false,status:409,json:async()=>({detail:'identity mismatch'})}) : base(url, opts))
    fireEvent.change(screen.getByLabelText('Tipo de evidencia'), {target:{value:'testnet'}})
    fireEvent.change(screen.getByLabelText('Directorio de sesión'), {target:{value:'logs/sessions/s'}})
    fireEvent.click(screen.getByRole('button',{name:'Ingerir evidencia'}))
    expect(await screen.findByRole('alert')).toHaveTextContent('409: identity mismatch')
    expect(JSON.parse(posts()[0][1].body)).toEqual({kind:'testnet',session_dir:'logs/sessions/s'})
  })
  it.each([
    ['key_unavailable', 'Clave de firma no disponible'],
    ['signing_failed', 'Falló la firma'],
    ['signing_disabled', 'Firma deshabilitada'],
    ['signature_missing', 'Falta la firma'],
    [null, '409: unsigned'],
    ['private secret', '409: unsigned'],
  ])('shows safe signing diagnostic %s', async (cause, expected) => {
    setup(); const base = fetch.getMockImplementation()
    fetch.mockImplementation((url, opts) => opts?.method === 'POST' ? Promise.resolve({ok:false,status:409,headers:new Headers(cause ? {'X-RTB-Evidence-Signing-Cause':cause} : {}),json:async()=>({detail:'unsigned'})}) : base(url, opts))
    fireEvent.change(screen.getByLabelText('Tipo de evidencia'), {target:{value:'testnet'}})
    fireEvent.change(screen.getByLabelText('Directorio de sesión'), {target:{value:'s'}})
    fireEvent.click(screen.getByRole('button',{name:'Ingerir evidencia'}))
    expect(await screen.findByRole('alert')).toHaveTextContent(expected)
    expect(screen.getByRole('alert')).not.toHaveTextContent('private secret')
  })
  it('sends explicit policy and real evidence opt-in', async () => {
    setup(); fireEvent.change(screen.getByLabelText('Mínimo de sesiones testnet'),{target:{value:'21'}})
    fireEvent.change(screen.getByLabelText('Edad máxima testnet (días)'),{target:{value:'0'}})
    fireEvent.click(screen.getByLabelText('Registrar evidencia APPROVED_FOR_REAL (nunca arma mainnet)'))
    run(); await waitFor(() => expect(posts()).toHaveLength(1))
    expect(JSON.parse(posts()[0][1].body)).toMatchObject({testnet_min_sessions:21,testnet_max_age_days:0,allow_real_approval_evidence:true})
  })
  it('clears candidate-specific evidence and policy when selection changes', async () => {
    const view = setup()
    fireEvent.click(screen.getByLabelText('Registrar evidencia APPROVED_FOR_REAL (nunca arma mainnet)'))
    fireEvent.change(screen.getByLabelText('Mínimo de sesiones testnet'), {target:{value:'21'}})
    fireEvent.change(screen.getByLabelText('Edad máxima testnet (días)'), {target:{value:'3'}})
    fireEvent.change(screen.getByLabelText('Tipo de evidencia'), {target:{value:'testnet'}})
    fireEvent.change(screen.getByLabelText('Directorio de sesión'), {target:{value:'session-a'}})
    fireEvent.change(screen.getByLabelText('Directorio de replay'), {target:{value:'replay-a'}})
    view.rerender(<CampaignActionsPanel selected={{...selected, candidate_id:'b', state:'TESTNET_PASSED'}} onRefresh={vi.fn()} />)
    expect(screen.getByLabelText('Registrar evidencia APPROVED_FOR_REAL (nunca arma mainnet)')).not.toBeChecked()
    expect(screen.getByLabelText('Mínimo de sesiones testnet')).toHaveValue(null)
    expect(screen.getByLabelText('Edad máxima testnet (días)')).toHaveValue(null)
    expect(screen.getByLabelText('Tipo de evidencia')).toHaveValue('paper')
    expect(screen.getByLabelText('Directorio de sesión')).toHaveValue('')
    expect(screen.getByLabelText('Directorio de replay')).toHaveValue('')
    run(); await waitFor(() => expect(posts()).toHaveLength(1))
    expect(new URL(posts()[0][0], 'http://localhost').pathname).toBe('/api/campaigns/c/candidates/b/run')
    expect(JSON.parse(posts()[0][1].body)).not.toHaveProperty('allow_real_approval_evidence')
  })
  it.each([[{status:'AWAITING_EVIDENCE',kind:'testnet'},'Ingerí evidencia de testnet'],[{status:'AWAITING_OWNER'},'Revisá la evidencia antes de continuar']])('shows next action for %s', async (result, hint) => {
    setup(result); run(); expect(await screen.findByText(hint)).toBeInTheDocument()
    const body = JSON.parse(posts()[0][1].body); expect(body).not.toHaveProperty('testnet_min_sessions'); expect(body).not.toHaveProperty('testnet_max_age_days'); expect(body).not.toHaveProperty('allow_real_approval_evidence')
  })
})
