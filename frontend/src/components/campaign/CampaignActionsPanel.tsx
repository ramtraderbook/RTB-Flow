import { useCallback, useEffect, useState } from 'react'
import { addVariant, approveParameters, campaignPreflight, createCampaign, discardCandidate, fetchCampaignJob, fetchCampaignJobs, fetchFunnel, fetchLibraryIndex, fetchStageRuns, freezeFunnel, ingestEvidence, listEvidence, isApiError, openFunnel, runCampaign, type CampaignJob, type EvidenceRecord, type FunnelData, type LibraryStrategy, type Preflight, type StageRun } from './campaignApi'
import CampaignTokenInput from './CampaignTokenInput'
import FunnelComparison from './FunnelComparison'
import { redactReservedWindowKeys } from './reservedWindowGuard'

type Identity = { campaign_id: string; candidate_id: string; state?: string; configurations?: { config_id: string; yaml_sha256: string }[] }
const guard = (s: string) => redactReservedWindowKeys(s).value
export default function CampaignActionsPanel({ selected, onRefresh, revision = 0, onDirtyChange }: { selected: Identity | null; onRefresh: () => void; revision?: number; onDirtyChange?: (dirty: boolean) => void }) {
  const [token, setToken] = useState('')
  const [library, setLibrary] = useState<LibraryStrategy[]>([])
  const [config, setConfig] = useState('')
  const [campaign, setCampaign] = useState('')
  const [candidate, setCandidate] = useState('')
  const [sha, setSha] = useState('')
  const [params, setParams] = useState('{}')
  const [reason, setReason] = useState('')
  const [k, setK] = useState(2)
  const [steps, setSteps] = useState(1)
  const [runTimeout, setRunTimeout] = useState(3600)
  const [cleanup, setCleanup] = useState(60)
  const [stagingRoot, setStagingRoot] = useState('')
  const [examples, setExamples] = useState('')
  const [smokeFrom, setSmokeFrom] = useState('')
  const [smokeTo, setSmokeTo] = useState('')
  const [actor, setActor] = useState('web-operator')
  const [latencyRoot, setLatencyRoot] = useState('')
  const [scenariosRoot, setScenariosRoot] = useState('')
  const [wfoShare, setWfoShare] = useState('')
  const [supersede, setSupersede] = useState('')
  const [supersedeReason, setSupersedeReason] = useState('')
  const [dsrMin, setDsrMin] = useState('')
  const [sensitivityTrials, setSensitivityTrials] = useState('')
  const [stage, setStage] = useState('')
  const [kind, setKind] = useState<'paper' | 'testnet'>('paper')
  const [sessionDir, setSessionDir] = useState('')
  const [replayDir, setReplayDir] = useState('')
  const [evidence, setEvidence] = useState<EvidenceRecord[]>([])
  const [minSessions, setMinSessions] = useState('')
  const [maxAge, setMaxAge] = useState('')
  const [realEvidence, setRealEvidence] = useState(false)
  const [dirty, setDirty] = useState(false)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [preflight, setPreflight] = useState<Preflight | null>(null)
  const [job, setJob] = useState<CampaignJob | null>(null)
  const [jobId, setJobId] = useState('')
  const [jobs, setJobs] = useState<CampaignJob[]>([])
  const [funnel, setFunnel] = useState<FunnelData | null>(null)
  const [runs, setRuns] = useState<StageRun[]>([])
  useEffect(() => { fetchLibraryIndex().then(setLibrary).catch(() => setError('No se pudo cargar la biblioteca.')) }, [])
  useEffect(() => { setConfig(selected?.configurations?.[0]?.config_id ?? ''); setSha(selected?.configurations?.[0]?.yaml_sha256 ?? ''); setPreflight(null); setJob(null); setJobId(''); setFunnel(null); setRuns([]); setJobs([]) }, [selected])
  useEffect(() => { setRealEvidence(false); setMinSessions(''); setMaxAge(''); setKind('paper'); setSessionDir(''); setReplayDir(''); setSupersede(''); setSupersedeReason('') }, [selected?.campaign_id, selected?.candidate_id])
  const refresh = useCallback(() => {
    if (!selected) return
    const id = selected.campaign_id
    fetchFunnel(id).then(setFunnel).catch(e => setError(isApiError(e) ? guard(e.detail) : 'No se pudo leer el funnel.'))
    fetchStageRuns(id).then(setRuns).catch(e => setError(isApiError(e) ? guard(e.detail) : 'No se pudieron leer etapas.'))
    fetchCampaignJobs(id).then(setJobs).catch(e => setError(isApiError(e) ? guard(e.detail) : 'No se pudieron leer trabajos.'))
  }, [selected])
  useEffect(() => { refresh() }, [refresh, revision])
  useEffect(() => {
    let active = true
    setEvidence([])
    if (selected) listEvidence(selected.campaign_id, selected.candidate_id).then(rows => { if (active) setEvidence(rows) }).catch(e => { if (active) setError(isApiError(e) ? guard(e.detail) : 'No se pudo leer evidencia.') })
    return () => { active = false }
  }, [selected?.campaign_id, selected?.candidate_id, revision])
  useEffect(() => { onDirtyChange?.(dirty); return () => onDirtyChange?.(false) }, [dirty, onDirtyChange])
  useEffect(() => {
    if (!jobId) return
    let active = true; let timer: ReturnType<typeof setTimeout>
    const poll = async () => { try { const result = await fetchCampaignJob(jobId); if (!active) return; setJob(result); if (['done', 'error', 'timeout'].includes(result.status)) { setJobId(''); refresh(); onRefresh() } else timer = setTimeout(poll, 2000) } catch (e) { if (active) { setError(isApiError(e) ? guard(e.detail) : 'No se pudo leer el trabajo.'); setJobId('') } } }
    void poll(); return () => { active = false; clearTimeout(timer) }
  }, [jobId, refresh, onRefresh])
  const act = async (action: () => Promise<unknown>) => { setBusy(true); setError(''); try { await action(); refresh(); onRefresh() } catch (e) { setError(isApiError(e) ? `${e.status}: ${guard(e.detail)}` : guard(e instanceof Error ? e.message : String(e))) } finally { setBusy(false) } }
  const mark = () => setDirty(true)
  const options = library.flatMap(s => (s.versions ?? []).flatMap(v => (v.configurations ?? []).map(c => ({ id: c.config_id, hash: v.yaml_sha256, strategy: s.strategy_id }))))
  const id = selected?.campaign_id ?? ''
  const cand = selected?.candidate_id ?? ''
  const result = job?.result ?? null
  const actionLabels: Record<string, string> = { rerun_with_config: 'Reanudar con la configuración optimizada', ingest_evidence: 'Ingerir evidencia', review_evidence: 'Revisar evidencia' }
  const jobHint = result?.status === 'AWAITING_EVIDENCE' && result.kind ? `Ingerí evidencia de ${guard(result.kind)}` : result?.status === 'AWAITING_OWNER' ? 'Revisá la evidencia antes de continuar' : ''
  const hint = selected?.state === 'MINTED' ? 'Ejecutar Cribado.' : selected?.state === 'CRIBADO_PASSED' && funnel?.funnel?.status?.toLowerCase() !== 'frozen' ? 'Esperar variantes hermanas y congelar el funnel.' : selected?.state === 'APPROVED_FOR_PAPER' ? 'Iniciar paper fuera de Campaign; Campaign solo ingiere evidencia.' : 'Revisar preflight y el estado antes de continuar.'
  return <section aria-label="Acciones de Campaign" className="campaign-evidence"><h2>Acciones operativas</h2><p>Paper, testnet y real se inician fuera de Campaign.</p>
    <CampaignTokenInput value={token} onChange={value => { setToken(value); mark() }} />
    {dirty && <button onClick={() => setDirty(false)}>Confirmar formulario y reanudar actualización automática</button>}
    <label>Configuración <select value={config} onChange={e => { setConfig(e.target.value); setSha(options.find(o => o.id === e.target.value)?.hash ?? ''); mark() }}><option value="">Seleccione</option>{options.map(o => <option key={o.id} value={o.id}>{guard(o.strategy)} · {guard(o.id)}</option>)}</select></label>
    <label>Nueva campaña <input value={campaign} onChange={e => { setCampaign(e.target.value); mark() }} /></label><label>Nuevo candidato / variante <input value={candidate} onChange={e => { setCandidate(e.target.value); mark() }} /></label>
    <button disabled={busy || !config || !campaign || !candidate} onClick={() => act(() => createCampaign({ config_id: config, campaign_id: campaign, candidate_id: candidate }, token))}>Crear campaña</button>
    <button disabled={busy || !id || !config || !candidate} onClick={() => act(() => addVariant(id, { config_id: config, candidate_id: candidate }, token))}>Agregar variante</button>
    {selected && <><p>Siguiente acción: {hint}</p>{jobHint && <p>{jobHint}</p>}<p>Seleccionado: {guard(id)} / {guard(cand)}</p>
      <h3>Evidencia ingerida</h3><ul>{evidence.map((row, index) => <li key={row.evidence_id ?? index}>{guard(row.kind ?? '—')} · {guard(row.session_id ?? '—')} · {guard(row.evidence_id?.slice(0, 8) ?? '—')} · {row.superseded === true || row.superseded_by != null ? 'Reemplazada' : 'Activa'} · {row.ingested_at_ms != null && Number.isFinite(new Date(row.ingested_at_ms).getTime()) ? new Date(row.ingested_at_ms).toISOString() : '—'} · {guard(row.snapshot_sha256?.slice(0, 8) ?? '—')}</li>)}</ul>
      <label>Tipo de evidencia <select value={kind} onChange={e => { setKind(e.target.value as 'paper' | 'testnet'); setSupersede(''); setSupersedeReason(''); mark() }}><option value="paper">paper</option><option value="testnet">testnet</option></select></label>
      <label>Directorio de sesión <input value={sessionDir} onChange={e => { setSessionDir(e.target.value); mark() }} /></label>
      <label>Directorio de replay <input value={replayDir} onChange={e => { setReplayDir(e.target.value); mark() }} /></label>
      <label>Reemplazar evidencia activa <select value={supersede} onChange={e => { setSupersede(e.target.value); mark() }}><option value="">No reemplazar</option>{evidence.filter(row => row.kind === kind && row.superseded !== true && !row.superseded_by && row.evidence_id).map(row => <option key={row.evidence_id} value={row.evidence_id ?? ''}>{guard(row.evidence_id?.slice(0, 8) ?? '—')} · {guard(row.session_id ?? '—')}</option>)}</select></label>
      {supersede && <label>Motivo del reemplazo <input value={supersedeReason} onChange={e => { setSupersedeReason(e.target.value); mark() }} /></label>}
      <button disabled={busy || !sessionDir.trim() || (kind === 'paper' && !replayDir.trim()) || (!!supersede && !supersedeReason.trim())} onClick={() => act(async () => { await ingestEvidence(id, cand, { kind, session_dir: sessionDir.trim(), ...(replayDir.trim() ? { replay_dir: replayDir.trim() } : {}), ...(supersede ? { supersede, supersede_reason: supersedeReason.trim() } : {}) }, token); setSupersede(''); setSupersedeReason(''); setEvidence(await listEvidence(id, cand)) })}>Ingerir evidencia</button>
      <label>SHA-256 esperado <input value={sha} onChange={e => { setSha(e.target.value); mark() }} /></label><label>Parámetros JSON <textarea value={params} onChange={e => { setParams(e.target.value); mark() }} /></label>
      <button disabled={busy} onClick={() => act(() => { let parsed: unknown; try { parsed = JSON.parse(params) } catch { throw new Error('Parámetros: JSON inválido.') } if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('Parámetros debe ser un objeto JSON.'); return approveParameters(id, cand, { config_id: config, params: parsed as Record<string, unknown>, expected_yaml_sha256: sha }, token) })}>Aprobar parámetros</button>
      <label>Etapa preflight <select value={stage} onChange={e => { setStage(e.target.value); mark() }}><option value="">Automática</option>{['cribado','replay','wfo','sensitivity','scenarios','latency','oos','approved_for_paper'].map(x => <option key={x}>{x}</option>)}</select></label>
      <button disabled={busy} onClick={() => act(async () => setPreflight(await campaignPreflight(id, cand, stage ? { stage } : {}, token)))}>Preflight</button>
      {preflight && <div><p>{preflight.ok ? 'Listo' : 'Bloqueado'}</p>{preflight.items.map(item => <p key={item.id}>{guard(item.severity)} · {guard(item.status)} · {guard(item.id)}: {guard(item.detail)}</p>)}</div>}
      <label>Pasos máximos <input type="number" min="1" value={steps} onChange={e => { setSteps(Number(e.target.value)); mark() }} /></label><label>Timeout run (s) <input type="number" min="1" value={runTimeout} onChange={e => { setRunTimeout(Number(e.target.value)); mark() }} /></label><label>Timeout cleanup (s) <input type="number" min="1" value={cleanup} onChange={e => { setCleanup(Number(e.target.value)); mark() }} /></label>
      <p>Staging root y examples son rutas del servidor y deben estar dentro del server results root.</p>
      <label>Staging root <input value={stagingRoot} onChange={e => { setStagingRoot(e.target.value); mark() }} /></label><label>Examples <input value={examples} onChange={e => { setExamples(e.target.value); mark() }} /></label>
      <label>Smoke desde <input type="date" value={smokeFrom} onChange={e => { setSmokeFrom(e.target.value); mark() }} /></label><label>Smoke hasta <input type="date" value={smokeTo} onChange={e => { setSmokeTo(e.target.value); mark() }} /></label><label>Actor <input value={actor} onChange={e => { setActor(e.target.value); mark() }} /></label>
      <label>Latency results root <input value={latencyRoot} onChange={e => { setLatencyRoot(e.target.value); mark() }} /></label><p>Ruta predeterminada del productor: results/latency_stress.</p>
      <label>Scenarios results root <input value={scenariosRoot} onChange={e => { setScenariosRoot(e.target.value); mark() }} /></label>
      <label>Concentración máxima WFO <input inputMode="decimal" value={wfoShare} onChange={e => { setWfoShare(e.target.value); mark() }} /></label><p>Referencia RTB-MT5: 0,65; vacío = sin umbral.</p>
      <label>Umbral mínimo DSR <input inputMode="decimal" value={dsrMin} onChange={e => { setDsrMin(e.target.value); mark() }} /></label>
      <label>Número de ensayos de sensibilidad <input inputMode="numeric" value={sensitivityTrials} onChange={e => { setSensitivityTrials(e.target.value); mark() }} /></label>
      <label>Mínimo de sesiones testnet <input type="number" min="1" step="1" placeholder="20" value={minSessions} onChange={e => { setMinSessions(e.target.value); mark() }} /></label>
      <label>Edad máxima testnet (días) <input type="number" min="0" step="1" placeholder="30" value={maxAge} onChange={e => { setMaxAge(e.target.value); mark() }} /></label>
      <p>política del proyecto: MAINNET_MIN_TESTNET_SESSIONS / MAINNET_EVIDENCE_MAX_AGE_DAYS</p>
      <label><input type="checkbox" checked={realEvidence} onChange={e => { setRealEvidence(e.target.checked); mark() }} />Registrar evidencia APPROVED_FOR_REAL (nunca arma mainnet)</label>
      <button disabled={busy || !!jobId || steps < 1 || runTimeout <= 0 || cleanup <= 0} onClick={() => act(async () => { if (!stagingRoot.trim() || !examples.trim() || !smokeFrom || !smokeTo || !actor.trim()) throw new Error('Staging root, examples, fechas y actor son requeridos.'); if (!/^\d{4}-\d{2}-\d{2}$/.test(smokeFrom) || !/^\d{4}-\d{2}-\d{2}$/.test(smokeTo) || smokeFrom > smokeTo) throw new Error('Fechas smoke inválidas: desde debe ser anterior o igual a hasta.'); const optional = { dsr_min: dsrMin.trim(), sensitivity_n_trials: sensitivityTrials.trim() }; const thresholds: { dsr_min?: number; sensitivity_n_trials?: number } = {}; for (const key of ['dsr_min', 'sensitivity_n_trials'] as const) { if (optional[key]) { const value = Number(optional[key]); if (!Number.isFinite(value)) throw new Error('Los valores de sensibilidad deben ser números finitos.'); thresholds[key] = value } } const wfoValue = wfoShare.trim() ? Number(wfoShare.trim().replace(',', '.')) : undefined; if (wfoValue !== undefined && (!Number.isFinite(wfoValue) || wfoValue <= 0 || wfoValue > 1)) throw new Error('Concentración WFO debe estar entre 0 y 1, excluyendo 0.'); const policy: { testnet_min_sessions?: number; testnet_max_age_days?: number; allow_real_approval_evidence?: boolean } = {}; for (const [key, raw, minimum] of [['testnet_min_sessions', minSessions, 1], ['testnet_max_age_days', maxAge, 0]] as const) { if (raw.trim()) { const value = Number(raw); if (!Number.isSafeInteger(value) || value < minimum) throw new Error('La política testnet requiere enteros válidos.'); policy[key] = value } } if (realEvidence) policy.allow_real_approval_evidence = true; const r = await runCampaign(id, cand, { max_steps: steps, run_timeout_s: runTimeout, cleanup_timeout_s: cleanup, staging_root: stagingRoot, examples, smoke_from: smokeFrom, smoke_to: smokeTo, actor, ...thresholds, ...policy, ...(latencyRoot.trim() ? { latency_results_root: latencyRoot.trim() } : {}), ...(scenariosRoot.trim() ? { scenarios_results_root: scenariosRoot.trim() } : {}), ...(wfoValue !== undefined ? { wfo_max_fold_profit_share: wfoValue } : {}) }, token); setJobId(r.job_id) })}>Ejecutar / reanudar</button>
      <p>Exit: 0 OK · 2 rechazado · 3 ocupado · 4 preflight bloqueado.</p>{job && <p role="status">Trabajo {guard(job.job_id)}: {guard(job.status)} · exit {job.exit_code ?? '—'} {job.exit_code != null ? ({ 0: 'OK', 2: 'rechazado', 3: 'ocupado', 4: 'preflight bloqueado' } as Record<number, string>)[job.exit_code] ?? '' : ''}{result && <> · resultado: {guard(result.status ?? 'no disponible')}{result.config_id && /^[0-9a-f]{64}$/.test(result.config_id) && <> · configuración: {result.config_id}</>}{result.next_action && Object.hasOwn(actionLabels, result.next_action) && <> · siguiente acción: {actionLabels[result.next_action]}</>}{result.kind && <> · tipo: {guard(result.kind)}</>}{result.state && <> · estado: {guard(result.state)}</>}{result.verdict && <> · veredicto: {guard(result.verdict)}</>}{result.steps != null && <> · pasos: {result.steps}</>}{result.count != null && <> · cantidad: {result.count}</>}{result.downstream_calls != null && <> · llamadas: {result.downstream_calls}</>}</>}</p>}
      <p>Trabajos: {jobs.map(j => `${guard(j.job_id)}: ${guard(j.status)}`).join(' · ') || 'ninguno'}</p>
      <label>Shortlist K <input type="number" min="1" value={k} onChange={e => { setK(Number(e.target.value)); mark() }} /></label><button disabled={busy || k < 1} onClick={() => act(() => openFunnel(id, k, token))}>Abrir funnel</button><button disabled={busy} onClick={() => act(() => freezeFunnel(id, token))}>Congelar funnel</button>
      <label>Motivo de descarte <input value={reason} onChange={e => { setReason(e.target.value); mark() }} /></label><button disabled={busy || !reason.trim()} onClick={() => act(() => discardCandidate(id, cand, reason, token))}>Descartar candidato</button>
      <button onClick={() => { refresh(); onRefresh() }}>Actualizar acciones</button>{funnel && <FunnelComparison funnel={funnel} runs={runs} />}
    </>}{error && <p role="alert">{error}</p>}
  </section>
}
