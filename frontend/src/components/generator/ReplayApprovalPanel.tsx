import { useEffect, useSyncExternalStore } from 'react'
import HelpPopover from './HelpPopover'
import { formatNumber } from '../../utils/formatNumber'
import { isInfMetric } from '../../utils/metricFormat'
import {
  replayFilterLabel,
  type FreshReplayPhase,
  type ReplayApproval,
} from '../../utils/freshReplayValidation'
import {
  getReplayValidationState,
  restoreReplayValidation,
  startReplayValidation,
  subscribeReplayValidation,
} from '../../utils/replayValidationStore'

const C = {
  ok: 'var(--color-positive)',
  bad: 'var(--color-negative)',
  muted: 'var(--color-text-secondary)',
  text: 'var(--color-text)',
  border: 'var(--color-border)',
  warn: 'var(--color-warning)',
}

const S: Record<string, any> = {
  box: { border: `1px solid ${C.border}`, borderRadius: 10, padding: 10, marginTop: 8 },
  title: { fontSize: 11, letterSpacing: 1, color: C.muted, textTransform: 'uppercase', marginBottom: 6 },
  note: { fontSize: 11, color: C.muted, lineHeight: 1.4 },
  badge: { display: 'inline-block', fontSize: 11, fontWeight: 600, padding: '2px 8px', borderRadius: 3 },
  table: { width: '100%', borderCollapse: 'collapse', marginTop: 8, fontSize: 11, fontFamily: 'monospace' },
  th: { textAlign: 'left', color: C.muted, fontWeight: 400, padding: '2px 6px', borderBottom: `1px solid ${C.border}` },
  td: { padding: '2px 6px', color: C.text },
  button: {
    fontSize: 11, height: 28, padding: '4px 10px', borderRadius: 6, cursor: 'pointer',
    background: 'var(--color-panel-alt)', color: C.text, border: `1px solid var(--color-border-strong)`,
  },
}

const INTEGER_FILTERS = new Set(['has_trades', 'min_trades', 'max_consecutive_losses'])

function formatCheckValue(filter: string, value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '—'
  if (isInfMetric(value)) return '∞'
  return formatNumber(value, INTEGER_FILTERS.has(filter) ? 0 : 2)
}

/** Verdict + one row per operator filter, evaluated on the full-window Replay. */
export function ReplayApprovalTable({ approval }: { approval: ReplayApproval }) {
  const approved = approval.verdict === 'APPROVED'
  const checks = Array.isArray(approval.checks) ? approval.checks : []
  const noTrades = checks.some(check => (check.filter === 'min_trades' || check.filter === 'has_trades') && check.observed === 0)
  return (
    <div data-testid="replay-approval">
      <span
        style={{
          ...S.badge,
          color: approved ? C.ok : C.bad,
          border: `1px solid ${approved ? C.ok : C.bad}`,
        }}
      >
        {approved ? 'APROBADA · Replay completo' : 'RECHAZADA · Replay completo'}
      </span>
      {approval.date_from && approval.date_to && (
        <span style={{ ...S.note, marginLeft: 8 }}>
          {approval.date_from} → {approval.date_to}
        </span>
      )}
      <table style={S.table}>
        <thead>
          <tr>
            <th style={S.th}>Filtro</th>
            <th style={{ ...S.th, textAlign: 'right' }}>Replay</th>
            <th style={{ ...S.th, textAlign: 'center' }}></th>
            <th style={{ ...S.th, textAlign: 'right' }}>Exigido</th>
            <th style={{ ...S.th, textAlign: 'center' }}>Resultado</th>
          </tr>
        </thead>
        <tbody>
          {checks.map((check) => (
            <tr key={check.filter}>
              <td style={S.td}>{replayFilterLabel(check.filter)}</td>
              <td style={{ ...S.td, textAlign: 'right' }}>{noTrades && check.filter === 'min_profit_factor' ? <span title="sin trades" aria-label="sin trades">—</span> : formatCheckValue(check.filter, check.observed)}</td>
              <td style={{ ...S.td, textAlign: 'center', color: C.muted }}>{check.comparison === '<=' ? '≤' : '≥'}</td>
              <td style={{ ...S.td, textAlign: 'right' }}>{formatCheckValue(check.filter, check.required)}</td>
              <td
                style={{ ...S.td, textAlign: 'center', color: check.passed ? C.ok : C.bad }}
                aria-label={check.passed ? 'cumple' : 'no cumple'}
              >
                {check.passed ? '✓ cumple' : '✗ no cumple'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

const PHASE_TEXT: Record<FreshReplayPhase, string> = {
  gates: 'Verificando fidelidad del motor; si hace falta se actualizan las pruebas (puede tardar unos 30 minutos)…',
  launching: 'Lanzando Replay Nautilus…',
  running: 'Replay en curso (tick por tick, puede tardar horas en ventanas largas)…',
  approving: 'Aplicando tus filtros sobre el Replay…',
}

type Props = {
  strategyId?: number | string | null
  runId?: string | null
  /** Verdict already stored for this strategy (fitness_json.replay_approval). */
  initialApproval?: ReplayApproval | null
  onValidated?: (approval: ReplayApproval | null, freshRunId: string) => void
}

/**
 * Next step for a Cribado candidate: run the full-window Replay and apply the
 * run's filters on faithful numbers. Shows where the strategy stands.
 */
export default function ReplayApprovalPanel({ strategyId, runId, initialApproval, onValidated }: Props) {
  // State lives outside React (keyed by strategy): the Replay can run for hours
  // and this panel unmounts on every tab/iteration change. Coming back must show
  // the run in progress, not an idle button that launches a second Replay.
  const state = useSyncExternalStore(
    subscribeReplayValidation,
    () => getReplayValidationState(strategyId),
  )
  useEffect(() => {
    if (strategyId !== null && strategyId !== undefined && runId) {
      void restoreReplayValidation(strategyId, runId)
    }
  }, [strategyId, runId])
  const approval = state.approval ?? initialApproval ?? null
  const { phase, freshRunId, error } = state

  const canValidate = strategyId !== null && strategyId !== undefined && !!runId
  const busy = phase !== null

  const handleValidate = async (supersedeInterrupted = false) => {
    if (!canValidate || busy) return
    const result = await startReplayValidation(strategyId as number | string, runId as string, supersedeInterrupted)
    if (!result.error && result.freshRunId) {
      onValidated?.(result.approval, result.freshRunId)
    }
  }

  return (
    <div style={S.box}>
      <div style={S.title}>Aprobación · Replay Nautilus de ventana completa</div>
      {!approval && (
        <div style={S.note}>
          <span>Candidata · Cribado aprox. · aprobación requiere Replay completo</span><HelpPopover label="Ayuda: Aprobación Replay">Esta estrategia es una <b style={{ color: C.warn }}>candidata</b>: pasó el Cribado, cuyas
          métricas son aproximadas. Solo queda <b>aprobada</b> si cumple tus filtros en un Replay
          Nautilus de toda la ventana (fills fieles).</HelpPopover>
        </div>
      )}
      {approval && <ReplayApprovalTable approval={approval} />}
      <div style={{ marginTop: 8, display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
        <button
          type="button"
          style={{ ...S.button, opacity: !canValidate || busy ? 0.5 : 1, cursor: !canValidate || busy ? 'default' : 'pointer' }}
          disabled={!canValidate || busy}
          onClick={() => void handleValidate()}
        >
          {approval ? 'Validar de nuevo con Replay completo' : 'Validar con Replay completo'}
        </button>
        {busy && (
          <span style={{ ...S.note, color: C.warn }} role="status">
            {PHASE_TEXT[phase as FreshReplayPhase]}
            {freshRunId ? ` (run ${freshRunId})` : ''}
          </span>
        )}
        {!canValidate && <span style={S.note}>Sin estrategia persistida para validar.</span>}
      </div>
      {state.interruptedReplayId && !busy && (
        <button type="button" style={S.button} onClick={() => void handleValidate(true)}>
          Relanzar de todos modos
        </button>
      )}
      {state.storageWarning && (
        <div style={{ ...S.note, color: C.warn, marginTop: 6 }} role="status">
          {state.storageWarning}
        </div>
      )}
      {error && (
        <div style={{ ...S.note, color: C.bad, marginTop: 6 }} role="alert">
          No se pudo validar: {error}
        </div>
      )}
    </div>
  )
}
