/**
 * Fresh full-window Replay Nautilus validation of a generator strategy.
 *
 * Single implementation of the "Validate fresh" flow shared by the AUTO results
 * table and the LLM panel: launch a no-cache `nautilus_trade_fill` replay over
 * the SAME window the strategy was screened on, wait for it to finish, then call
 * the promote gate. The gate re-applies the run's operator filters on the
 * Replay metrics and answers with `replay_approval` — the only source of an
 * "approved" verdict (Cribado metrics are approximate and only pre-filter).
 */

export type ReplayApprovalCheck = {
  filter: string
  observed: number | null
  required: number | null
  comparison: '>=' | '<='
  passed: boolean
}

export type ReplayApproval = {
  schema_version?: string
  verdict: 'APPROVED' | 'REJECTED'
  source?: string
  nautilus_run_id?: string
  date_from?: string
  date_to?: string
  checks: ReplayApprovalCheck[]
}

export type FreshReplayPhase = 'gates' | 'launching' | 'running' | 'approving'

export type FreshReplayOptions = {
  strategyId: number | string
  runId: string
  /** Existing run to poll; the caller must first verify its candidate association. */
  resumeRunId?: string
  supersedeInterrupted?: boolean
  onLaunchContext?: (context: { dateFrom: string; dateTo: string; capital: number; leverage: number }) => void
  /** Forget the launch marker once rejection or terminal status is certain. */
  onDefinitiveOutcome?: () => void
  /** Called on each phase change; `running` carries the fresh run id. */
  onPhase?: (phase: FreshReplayPhase, freshRunId?: string) => void
  pollMs?: number
  /** A full-window replay is tick-level and can take hours; do not cut it short. */
  maxWaitMs?: number
  sleep?: (ms: number) => Promise<void>
}

export const DEFAULT_POLL_MS = 3000
export const DEFAULT_MAX_WAIT_MS = 24 * 60 * 60 * 1000

const PREFLIGHT_REASONS: Record<string, string> = {
  no_operator_filters: 'its run stored no filters to apply',
  no_date_window: 'its run has no date window',
  invalid_operator_filters: 'the filters stored with its run are invalid',
}

/** Consecutive 404s on the status endpoint before giving up on a run. */
const MAX_NOT_FOUND_POLLS = 3

/** A terminal polling outcome that must not be swallowed as a transient error. */
class ReplayTerminalError extends Error {}

function detailMessage(data: any, fallback: string): string {
  const detail = data && data.detail
  if (!detail) return fallback
  if (typeof detail === 'string') return detail
  return detail.message || JSON.stringify(detail)
}

export async function validateWithFreshReplay(
  options: FreshReplayOptions,
): Promise<{ freshRunId: string; replayApproval: ReplayApproval | null }> {
  const { strategyId, runId, onPhase } = options
  const pollMs = options.pollMs ?? DEFAULT_POLL_MS
  const maxWaitMs = options.maxWaitMs ?? DEFAULT_MAX_WAIT_MS
  const sleep = options.sleep ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)))

  if (!runId) {
    throw new Error('No active run context for promotion (load a run first)')
  }
  let freshRunId = options.resumeRunId
  if (!freshRunId) {
  onPhase?.('launching')

  // 0. Cheap preflight: without the run's window or filters the approval would
  //    fail closed only AFTER the hours-long Replay. Refuse to launch instead.
  //    An older backend without this endpoint (non-OK answer) does not block.
  const preflightResp = await fetch(`/api/generator/strategies/${strategyId}/replay-approval-preflight`)
  if (preflightResp.ok) {
    const preflight: any = await preflightResp.json().catch(() => ({}))
    if (preflight && preflight.ready === false && preflight.reason === 'replay_cannot_validate') {
      const keys = Array.isArray(preflight.unsupported_indicators) ? preflight.unsupported_indicators.join(', ') : ''
      throw new Error(
        `This strategy cannot be approved by a Replay: it uses indicators the Replay does not validate (${keys}), so the run would end EXPERIMENTAL. No Replay was launched.`,
      )
    }
    if (preflight && preflight.ready === false) {
      throw new Error(
        `This strategy cannot be approved by a Replay: ${PREFLIGHT_REASONS[preflight.reason] || preflight.reason || 'unknown reason'}. No Replay was launched.`,
      )
    }
    if (preflight.fidelity_refresh === true) {
      onPhase?.('gates')
      let response = await fetch(`/api/generator/strategies/${strategyId}/prepare-replay`, { method: 'POST' })
      let ready = false
      for (let i = 0; i < Math.max(1, Math.ceil(maxWaitMs / pollMs)); i++) {
        const gate = await response.json().catch(() => ({}))
        if (!response.ok) throw new Error(detailMessage(gate, 'Fidelity preparation unavailable; no Replay launched'))
        if (gate.status === 'ready') { ready = true; break }
        if (!['running', 'needed'].includes(gate.status)) {
          throw new Error(gate.message || 'Fidelity gates did not pass; no Replay launched')
        }
        await sleep(pollMs)
        response = await fetch('/api/generator/fidelity-gates')
      }
      if (!ready) throw new Error('Fidelity gates still pending; no Replay launched. Check again later.')
      onPhase?.('launching')
    }
  }

  // 1. Run meta. The fresh replay MUST cover the window the strategy was screened
  //    on, or the server window gate (PROMOTION_WINDOW_MISMATCH) rejects it.
  const runResp = await fetch(`/api/generator/runs/${runId}`)
  const run: any = runResp.ok ? await runResp.json() : {}
  const dateFrom = run.full_replay_window?.date_from ?? run.date_from
  const dateTo = run.full_replay_window?.date_to ?? run.date_to
  if (!dateFrom || !dateTo) {
    throw new Error('Run has no date window; cannot launch a faithful fresh replay')
  }
  const capital = run.initial_capital != null ? run.initial_capital : 500
  const leverage = run.leverage != null ? run.leverage : 5
  const config = run.config ?? {}
  const feesPct = config.fees_pct ?? (config.taker_fee != null ? config.taker_fee * 100 : 0.055)
  const makerFeesPct = config.maker_fees_pct ?? (config.maker_fee != null ? config.maker_fee * 100 : 0.02)
  const slippagePct = config.slippage_pct ?? 0.01

  // 2. Strategy YAML (list rows are light).
  const detailResp = await fetch(`/api/generator/strategies/${strategyId}`)
  const detail: any = detailResp.ok ? await detailResp.json() : {}
  const yamlContent = detail.yaml_content || ''
  if (!yamlContent) {
    throw new Error('No yaml_content for strategy; cannot launch inline fresh replay')
  }

  // Persist an ambiguous launch marker before dispatch; a lost response must not cause a duplicate.
  options.onLaunchContext?.({ dateFrom, dateTo, capital, leverage })
  // 3. Launch the fresh replay (no cache, faithful fills).
  const launchResp = await fetch('/api/nautilus/backtest/run', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      yaml_content: yamlContent,
      generator_association: { strategy_id: Number(strategyId), generator_run_id: runId },
      date_from: dateFrom,
      date_to: dateTo,
      capital,
      leverage,
      slippage_pct: slippagePct,
      fees_pct: feesPct,
      maker_fees_pct: makerFeesPct,
      execution_mode: 'nautilus_trade_fill',
      planner_mode: 'warn',
      cache_mode: 'none',
      ...(options.supersedeInterrupted ? { supersede_interrupted: true } : {}),
    }),
  })
  const launchData: any = launchResp.ok ? await launchResp.json() : await launchResp.json().catch(() => ({}))
  if (!launchResp.ok) {
    options.onDefinitiveOutcome?.()
    const error = new Error(detailMessage(launchData, 'Nautilus fresh launch failed')) as Error & { interruptedReplayId?: string }
    if (launchData?.detail?.code === 'interrupted_replay_exists' && typeof launchData.detail.run_id === 'string') error.interruptedReplayId = launchData.detail.run_id
    throw error
  }
  freshRunId = launchData.run_id || launchData.id
  if (!freshRunId) {
    throw new Error('Fresh launch returned no run_id')
  }
  }

  // 4. Wait for the run to finish BEFORE promoting: the gate requires status=done.
  if (!freshRunId) throw new Error('Fresh run id unavailable')
  onPhase?.('running', freshRunId)
  const maxPolls = Math.max(1, Math.ceil(maxWaitMs / pollMs))
  let finished = false
  let notFoundStreak = 0
  for (let i = 0; i < maxPolls; i++) {
    let st: any = {}
    try {
      const stResp = await fetch(`/api/nautilus/backtest/runs/${freshRunId}/status`)
      if (stResp.ok) {
        st = await stResp.json()
        notFoundStreak = 0
      } else if (stResp.status === 404) {
        // The backend keeps replay state in memory: after a restart (or once the
        // run is evicted) it answers 404 forever. Do not wait hours for it.
        notFoundStreak += 1
        if (notFoundStreak >= MAX_NOT_FOUND_POLLS) {
          throw new ReplayTerminalError(
            `Fresh replay ${freshRunId} is no longer known to the backend (it may have restarted). Launch the validation again.`,
          )
        }
      }
    } catch (e) {
      if (e instanceof ReplayTerminalError) throw e
      st = {} // transient fetch error — fall through to the inter-poll wait
    }
    if (['error', 'cancelled', 'interrupted'].includes(st.status)) options.onDefinitiveOutcome?.()
    if (st.status === 'done') {
      finished = true
      break
    }
    if (st.status === 'interrupted') {
      throw new Error(`Fresh replay ${freshRunId} is interrupted or its status is unknown; it was not restarted.`)
    }
    if (st.status === 'error') {
      throw new Error(`Fresh replay failed: ${st.error_msg || 'unknown error'}`)
    }
    if (st.status === 'cancelled') {
      throw new Error(`Fresh replay ${freshRunId} was cancelled before finishing; nothing was recorded.`)
    }
    await sleep(pollMs)
  }
  if (!finished) {
    throw new Error(
      `Fresh replay did not finish in time (run ${freshRunId} still running). Reload the run and retry promotion once it completes.`,
    )
  }

  // 5. Promote gate: fidelity/identity/window checks + operator filters on the
  //    Replay metrics. Surface a rejection instead of swallowing it.
  onPhase?.('approving', freshRunId)
  const promoteResp = await fetch(`/api/generator/strategies/${strategyId}/promote`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ nautilus_run_id: freshRunId }),
  })
  if (!promoteResp.ok) {
    if (promoteResp.status >= 400 && promoteResp.status <= 599) options.onDefinitiveOutcome?.()
    const errData = await promoteResp.json().catch(() => ({}))
    throw new Error(detailMessage(errData, `Promotion rejected (HTTP ${promoteResp.status})`))
  }
  const promoteData: any = await promoteResp.json().catch(() => ({}))
  const approval = promoteData && promoteData.replay_approval
  return {
    freshRunId,
    replayApproval: approval && typeof approval === 'object' ? (approval as ReplayApproval) : null,
  }
}

const FILTER_LABELS: Record<string, string> = {
  has_trades: 'Tiene operaciones',
  min_profit_factor: 'Profit factor',
  max_drawdown_pct: 'Drawdown máx. %',
  min_trades: 'Operaciones',
  min_win_rate: 'Win rate %',
  max_consecutive_losses: 'Pérdidas consecutivas',
  min_avg_trade_pnl: 'PnL medio por trade $',
  max_stagnation_pct: 'Estancamiento %',
  min_payout_ratio: 'Payout',
}

export function replayFilterLabel(filter: string): string {
  return FILTER_LABELS[filter] || filter
}

/** Names of the filters a rejected approval failed, for one-line summaries. */
export function failedReplayFilters(approval: ReplayApproval | null | undefined): string[] {
  const checks = approval && Array.isArray(approval.checks) ? approval.checks : []
  return checks.filter((c) => c && c.passed === false).map((c) => replayFilterLabel(c.filter))
}
