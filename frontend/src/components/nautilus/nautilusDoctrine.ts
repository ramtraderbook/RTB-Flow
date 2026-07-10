/**
 * nautilusDoctrine — the single source of truth, on the frontend, for what a
 * given backtest configuration MEANS and what it can be trusted for.
 *
 * Everything here is pure and testable. It mirrors, field by field, the
 * backend classifier `_classify_result()` in scripts/run_backtest_nautilus.py.
 * If that function changes, this file must change with it — the whole point is
 * that the UI can tell the user the trust level of a run BEFORE launching it,
 * instead of revealing it afterwards in a banner.
 */

export type ExecutionMode =
  | 'nautilus_trade_fill'
  | 'compat_fixed_slippage'
  | 'nautilus_l2_fill'

export type PlannerMode = 'warn' | 'strict' | 'compat'

export type CacheMode = 'none' | 'nautilus_native'

export type ResultClass =
  | 'VALIDATED'
  | 'SCREENING'
  | 'COMPAT'
  | 'EXPERIMENTAL'
  | 'BLOCKED'

export type Severity = 'ok' | 'info' | 'warn' | 'danger'

/** The configuration subset that determines the trust level of a run. */
export interface DoctrineConfig {
  executionMode: ExecutionMode
  plannerMode: PlannerMode
  cacheMode: CacheMode
  maxTicks: number | null
  latencyMs: number
  legacyBarExits: boolean
  parityReport: boolean
  /** Days inside [from, to] with no aggTrades on disk. Known before the run. */
  daysMissing?: string[]
  /**
   * Whether the day list could actually be loaded from the backend. Defaults to
   * true (current behavior). When false, missing days CANNOT be ruled out, so a
   * VALIDATED prediction must not claim to be certain-clean.
   */
  coverageKnown?: boolean
  /** Extra submit latency (ms). Part of a preset's known state (FIX-8). */
  insertLatencyMs?: number
  /** Extra cancel latency (ms). Part of a preset's known state (FIX-8). */
  cancelLatencyMs?: number
  /** Imbalance warmup (days). Part of a preset's known state (FIX-8). */
  imbalanceWarmupDays?: number
}

// ── Result classes ────────────────────────────────────────────────────────────

export interface ResultClassMeta {
  severity: Severity
  headline: string
  meaning: string
  /** What the trader is allowed to do with a result of this class. */
  allowed: string
  forbidden: string
}

export const RESULT_CLASS_META: Record<ResultClass, ResultClassMeta> = {
  VALIDATED: {
    severity: 'ok',
    headline: 'Trustworthy for promotion',
    meaning:
      'Fresh tick-by-tick replay with native SimulatedExchange fills, all fidelity gates passed, full data coverage and a fully supported indicator plan.',
    allowed: 'Rank strategies, compare PnL, promote a finalist to paper trading.',
    forbidden: 'Nothing — this is the highest trust level the backtester can emit.',
  },
  SCREENING: {
    severity: 'warn',
    headline: 'Signals only — PnL is NOT real',
    meaning:
      'Evaluated from cached 5-minute indicator snapshots (Cribado). Exits resolve at bar close, not tick by tick, so PnL and win rate are approximate BY DESIGN.',
    allowed: 'Answer one question: "does this strategy generate signals at all?"',
    forbidden:
      'Never rank, never compare PnL/WR, never promote. A profitable Cribado run means nothing until a fresh replay confirms it.',
  },
  COMPAT: {
    severity: 'warn',
    headline: 'Baseline fills — debug only',
    meaning:
      'Ticks feed the indicators, but fills come from the legacy TradeSimulator with fixed slippage instead of the Nautilus SimulatedExchange.',
    allowed: 'Reproduce a legacy baseline, or diff against a native run to hunt a fill discrepancy.',
    forbidden: 'Do not treat this PnL as what paper or real trading would produce.',
  },
  EXPERIMENTAL: {
    severity: 'danger',
    headline: 'Something degraded the run',
    meaning:
      'The engine refuses to certify this result. Causes include a truncated replay (Max Ticks), missing data days, unsupported indicators in the plan, stale fidelity gates, or a plan built only from SCREENING-tier actors.',
    allowed: 'Inspect and debug.',
    forbidden: 'Do not promote. Do not claim edge. Fix the cause and re-run.',
  },
  BLOCKED: {
    severity: 'danger',
    headline: 'The run cannot produce a usable result',
    meaning:
      'Either the execution mode is not implemented, or a fidelity gate / parity check failed outright.',
    allowed: 'Read the failed gates and fix the configuration.',
    forbidden: 'Everything else.',
  },
}

// ── Pre-run prediction ────────────────────────────────────────────────────────

export interface Prediction {
  /** Best achievable class given the config, assuming everything unknown goes well. */
  resultClass: ResultClass
  /**
   * True when the class is fully determined by configuration alone. False when
   * the engine could still demote it based on facts only known at run time
   * (fidelity gate freshness, actor-plan completeness, promotability).
   */
  certain: boolean
  /** Config choices that already pin or demote the class. Plain language. */
  reasons: string[]
  /** Run-time facts that could still demote the class further. */
  demotionRisks: string[]
}

/**
 * Mirrors `_classify_result()` precedence:
 *   used_cache → SCREENING
 *   nautilus_trade_fill → gate/plan/coverage/max_ticks checks → VALIDATED | EXPERIMENTAL
 *   compat_fixed_slippage → COMPAT
 *   otherwise → BLOCKED
 */
export function predictResultClass(cfg: DoctrineConfig): Prediction {
  const reasons: string[] = []
  const demotionRisks: string[] = []

  if (cfg.executionMode === 'nautilus_l2_fill') {
    return {
      resultClass: 'BLOCKED',
      certain: true,
      reasons: ['L2 book-aware fills are not implemented (Phase 5). This run cannot classify.'],
      demotionRisks: [],
    }
  }

  if (cfg.cacheMode === 'nautilus_native') {
    reasons.push('Cribado cache is on, so the engine always labels the result SCREENING.')
    if (cfg.executionMode !== 'compat_fixed_slippage') {
      reasons.push('Cribado requires Execution Mode = Replay compat; the run would be rejected.')
    }
    return { resultClass: 'SCREENING', certain: true, reasons, demotionRisks: [] }
  }

  if (cfg.executionMode === 'compat_fixed_slippage') {
    reasons.push('TradeSimulator fills are never certified, so the result is always COMPAT.')
    return { resultClass: 'COMPAT', certain: true, reasons, demotionRisks: [] }
  }

  // nautilus_trade_fill, fresh replay — the only path to VALIDATED.
  const demoted: string[] = []

  if (cfg.maxTicks != null && cfg.maxTicks > 0) {
    demoted.push(`Max Ticks = ${cfg.maxTicks} truncates the replay, which forces EXPERIMENTAL.`)
  }
  if (cfg.daysMissing && cfg.daysMissing.length > 0) {
    const n = cfg.daysMissing.length
    demoted.push(
      `${n} day${n === 1 ? '' : 's'} in this range ${n === 1 ? 'has' : 'have'} no aggTrades on disk, which forces EXPERIMENTAL.`,
    )
  }

  if (demoted.length > 0) {
    // FIX-6: even an already-demoted EXPERIMENTAL native run can be dragged to
    // BLOCKED by the parity override. When parity is on, this is NOT certain.
    const experimentalRisks: string[] = []
    if (cfg.parityReport) {
      experimentalRisks.push(
        'Parity report is on: if native and compat fills diverge, the result is downgraded to BLOCKED.',
      )
    }
    return {
      resultClass: 'EXPERIMENTAL',
      certain: experimentalRisks.length === 0,
      reasons: demoted,
      demotionRisks: experimentalRisks,
    }
  }

  reasons.push('Fresh tick replay with native fills — the only configuration that can reach VALIDATED.')

  // FIX-1c: coverage could not be verified — missing days cannot be ruled out.
  if (cfg.coverageKnown === false) {
    demotionRisks.push(
      'Data coverage is unknown (the day list could not be loaded), so missing days cannot be ruled out.',
    )
  }

  if (cfg.plannerMode === 'warn') {
    demotionRisks.push(
      'If the strategy uses an indicator that has no Nautilus actor, Planner Mode "warn" lets the run proceed but demotes the result to EXPERIMENTAL.',
    )
  }
  if (cfg.plannerMode === 'compat') {
    demotionRisks.push(
      'Planner Mode "compat" silences unsupported-indicator errors. Those conditions read as no-value while the run still looks clean.',
    )
  }
  demotionRisks.push(
    'The result is demoted to EXPERIMENTAL if the fidelity gates are stale or were never run.',
  )
  demotionRisks.push(
    'The result is demoted to EXPERIMENTAL if the actor plan contains SCREENING-tier depth actors, which are not promotable.',
  )
  if (cfg.legacyBarExits) {
    reasons.push(
      'Legacy bar exits are on: SL/TP resolve at 5-minute bar close instead of intrabar tick order.',
    )
  }
  if (cfg.parityReport) {
    demotionRisks.push(
      'Parity report is on: if native and compat fills diverge, the result is downgraded to BLOCKED.',
    )
  }

  return { resultClass: 'VALIDATED', certain: false, reasons, demotionRisks }
}

// ── Field relevance ───────────────────────────────────────────────────────────

export interface FieldRelevance {
  active: boolean
  /** Why the field does nothing in the current configuration. */
  reason?: string
}

/**
 * Slippage % is only consumed by the TradeSimulator. Under native fills the
 * engine matches against real ticks and prints "N/A (native market matching)",
 * so showing an editable slippage box there is a lie.
 */
export function slippageRelevance(cfg: Pick<DoctrineConfig, 'executionMode'>): FieldRelevance {
  if (cfg.executionMode === 'compat_fixed_slippage') return { active: true }
  return {
    active: false,
    reason: 'Native fills match against real ticks, so this value is ignored.',
  }
}

/** Maker fees only bite when a resting TP LIMIT can fill as maker. */
export function makerFeeRelevance(
  cfg: Pick<DoctrineConfig, 'executionMode' | 'legacyBarExits'>,
): FieldRelevance {
  if (cfg.executionMode === 'nautilus_trade_fill' && !cfg.legacyBarExits) return { active: true }
  return {
    active: false,
    reason: 'Only native bracket exits can fill a take-profit as maker. Every other exit is a taker market order.',
  }
}

/** Latency is modelled on the fresh replay venue only. */
export function latencyRelevance(cfg: Pick<DoctrineConfig, 'cacheMode'>): FieldRelevance {
  if (cfg.cacheMode === 'none') return { active: true }
  return {
    active: false,
    reason: 'The Cribado cache replays no venue, so latency cannot be modelled.',
  }
}

// ── Config validity ───────────────────────────────────────────────────────────

export interface ConfigProblem {
  field: string
  severity: 'error' | 'warning'
  message: string
}

/**
 * Every reason the RUN button could be disabled, as user-readable text.
 * A greyed-out button with no explanation is the single worst thing a form
 * can do to someone who is about to risk money on the answer.
 */
export function configProblems(cfg: DoctrineConfig): ConfigProblem[] {
  const problems: ConfigProblem[] = []

  if (cfg.executionMode === 'nautilus_l2_fill') {
    problems.push({
      field: 'executionMode',
      severity: 'error',
      message: 'L2 book-aware fills are not implemented yet (Phase 5). Pick another execution mode.',
    })
  }

  if (cfg.cacheMode === 'nautilus_native' && cfg.executionMode !== 'compat_fixed_slippage') {
    problems.push({
      field: 'cacheMode',
      severity: 'error',
      message:
        'The Cribado cache only works with Execution Mode = Replay compat. Use the "Cribado" preset to set both at once.',
    })
  }

  if (cfg.maxTicks != null && cfg.maxTicks > 0) {
    problems.push({
      field: 'maxTicks',
      severity: 'warning',
      message:
        'Max Ticks truncates the replay. In a fresh native replay, any value here caps the result at EXPERIMENTAL.',
    })
  }

  if (cfg.plannerMode === 'compat') {
    problems.push({
      field: 'plannerMode',
      severity: 'warning',
      message:
        'Planner Mode "compat" downgrades unsupported indicators to advisory warnings. Conditions on those indicators silently read as no-value.',
    })
  }

  if (cfg.latencyMs > 0 && cfg.cacheMode !== 'none') {
    problems.push({
      field: 'latencyMs',
      severity: 'warning',
      message: 'Latency is ignored on the Cribado path — there is no venue to delay.',
    })
  }

  if (cfg.legacyBarExits) {
    problems.push({
      field: 'legacyBarExits',
      severity: 'warning',
      message:
        'Legacy bar exits revert SL/TP to the pre-ADR-0009 bar-close heuristic. Use only to reproduce an old baseline.',
    })
  }

  return problems
}

// ── Presets: the promotion ladder, as three buttons ───────────────────────────

/**
 * A preset is a KNOWN state: applying it must define every fidelity-vs-baseline
 * knob, not just the doctrine-relevant ones, so a leftover value can never
 * survive an apply or fake a "matches preset" badge (FIX-8). Maker fee is
 * deliberately NOT here — it is a user economic input, not a baseline knob.
 */
export interface PresetConfig
  extends Pick<
    DoctrineConfig,
    'executionMode' | 'plannerMode' | 'cacheMode' | 'maxTicks' | 'latencyMs' | 'legacyBarExits' | 'parityReport'
  > {
  insertLatencyMs: number
  cancelLatencyMs: number
  imbalanceWarmupDays: number
}

export interface Preset {
  id: string
  name: string
  tagline: string
  /** When a trader should reach for this. */
  when: string
  yields: ResultClass
  config: PresetConfig
}

export const PRESETS: Preset[] = [
  {
    id: 'screening',
    name: 'Cribado',
    tagline: 'Fast filter — does it even fire?',
    when: 'You have many candidate strategies and you want to discard the ones that never generate a signal. Minutes, not hours.',
    yields: 'SCREENING',
    config: {
      executionMode: 'compat_fixed_slippage',
      plannerMode: 'warn',
      cacheMode: 'nautilus_native',
      maxTicks: null,
      latencyMs: 0,
      legacyBarExits: false,
      parityReport: false,
      insertLatencyMs: 0,
      cancelLatencyMs: 0,
      imbalanceWarmupDays: 0,
    },
  },
  {
    id: 'validation',
    name: 'Validación',
    tagline: 'The honest run, before paper',
    when: 'You have a finalist and you need the PnL you would actually have made. This is the only configuration that can return VALIDATED.',
    yields: 'VALIDATED',
    config: {
      executionMode: 'nautilus_trade_fill',
      plannerMode: 'strict',
      cacheMode: 'none',
      maxTicks: null,
      latencyMs: 0,
      legacyBarExits: false,
      parityReport: false,
      insertLatencyMs: 0,
      cancelLatencyMs: 0,
      imbalanceWarmupDays: 0,
    },
  },
  {
    id: 'stress',
    name: 'Latency stress',
    tagline: 'How optimistic was that edge?',
    when: 'Your finalist came back VALIDATED at zero latency. Re-run it with a realistic 50 ms round-trip and see how much of the edge survives.',
    yields: 'VALIDATED',
    config: {
      executionMode: 'nautilus_trade_fill',
      plannerMode: 'strict',
      cacheMode: 'none',
      maxTicks: null,
      latencyMs: 50,
      legacyBarExits: false,
      parityReport: false,
      insertLatencyMs: 0,
      cancelLatencyMs: 0,
      imbalanceWarmupDays: 0,
    },
  },
  {
    id: 'debug',
    name: 'Fill debug',
    tagline: 'Native run with the parity check on',
    when: 'You suspect the native and compat fill engines disagree. This runs a native replay with the parity check ON — if the two diverge beyond tolerance the result is BLOCKED rather than trusted. Then diff it against a separate compat run to see where the fills part ways.',
    yields: 'VALIDATED',
    config: {
      // FIX-5 (option B): the parity diagnostic only runs under native fills; the
      // engine records "skipped_not_native_mode" in compat, so the old compat
      // preset advertised a no-op. Native + parity is where divergence is caught.
      executionMode: 'nautilus_trade_fill',
      plannerMode: 'strict',
      cacheMode: 'none',
      maxTicks: null,
      latencyMs: 0,
      legacyBarExits: false,
      parityReport: true,
      insertLatencyMs: 0,
      cancelLatencyMs: 0,
      imbalanceWarmupDays: 0,
    },
  },
]

/** Which preset, if any, the current config exactly matches. */
export function matchPreset(cfg: DoctrineConfig): Preset | null {
  return (
    PRESETS.find(
      (p) =>
        p.config.executionMode === cfg.executionMode &&
        p.config.plannerMode === cfg.plannerMode &&
        p.config.cacheMode === cfg.cacheMode &&
        (p.config.maxTicks ?? null) === (cfg.maxTicks ?? null) &&
        p.config.latencyMs === cfg.latencyMs &&
        p.config.legacyBarExits === cfg.legacyBarExits &&
        p.config.parityReport === cfg.parityReport &&
        // FIX-8: a leftover fidelity knob must break the "matches preset" badge.
        (p.config.insertLatencyMs ?? 0) === (cfg.insertLatencyMs ?? 0) &&
        (p.config.cancelLatencyMs ?? 0) === (cfg.cancelLatencyMs ?? 0) &&
        (p.config.imbalanceWarmupDays ?? 0) === (cfg.imbalanceWarmupDays ?? 0),
    ) ?? null
  )
}

// ── Date coverage ─────────────────────────────────────────────────────────────

/**
 * Days in [from, to] with no aggTrades file on disk.
 *
 * Takes the explicit set of available days rather than a [min, max] envelope,
 * because the archive can have internal holes and a range check would call a
 * gap "covered".
 */
export function missingDays(from: string, to: string, availableDays: Iterable<string>): string[] {
  if (!from || !to || from > to) return []
  const available = availableDays instanceof Set ? availableDays : new Set(availableDays)
  if (available.size === 0) return []

  const out: string[] = []
  const cursor = new Date(`${from}T00:00:00Z`)
  const end = new Date(`${to}T00:00:00Z`)
  if (Number.isNaN(cursor.getTime()) || Number.isNaN(end.getTime())) return []

  // Guard against a pathological range locking the browser.
  const MAX_DAYS = 3650
  let guard = 0
  while (cursor <= end && guard < MAX_DAYS) {
    const iso = cursor.toISOString().slice(0, 10)
    if (!available.has(iso)) out.push(iso)
    cursor.setUTCDate(cursor.getUTCDate() + 1)
    guard += 1
  }
  return out
}
