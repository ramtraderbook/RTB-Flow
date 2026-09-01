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
  l2ManifestPath?: string
  l2AuthorityPath?: string
  l2ProjectId?: string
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
    headline: 'Confiable para promover',
    meaning:
      'Replay fresco tick a tick con fills nativos del SimulatedExchange, todos los gates de fidelidad pasados, cobertura de datos completa y un plan de indicadores totalmente soportado.',
    allowed: 'Rankear estrategias, comparar PnL, promover un finalista a paper trading.',
    forbidden: 'Nada — es el nivel de confianza más alto que el backtester puede emitir.',
  },
  SCREENING: {
    severity: 'warn',
    headline: 'Solo señales — el PnL NO es real',
    meaning:
      'Evaluado desde snapshots de indicadores de 5 minutos cacheados (Cribado). Los exits se resuelven al cierre de vela, no tick a tick, así que el PnL y el win rate son aproximados POR DISEÑO.',
    allowed: 'Responder una sola pregunta: "¿esta estrategia genera señales?"',
    forbidden:
      'Nunca rankear, nunca comparar PnL/WR, nunca promover. Un run de Cribado rentable no significa nada hasta que un replay fresco lo confirme.',
  },
  COMPAT: {
    severity: 'warn',
    headline: 'Fills de baseline — solo debug',
    meaning:
      'Los ticks alimentan los indicadores, pero los fills salen del viejo TradeSimulator con slippage fijo en vez del SimulatedExchange de Nautilus.',
    allowed: 'Reproducir un baseline legacy, o comparar contra un run nativo para cazar una discrepancia de fills.',
    forbidden: 'No tomes este PnL como lo que produciría el trading en paper o real.',
  },
  EXPERIMENTAL: {
    severity: 'danger',
    headline: 'Algo degradó el run',
    meaning:
      'El motor se niega a certificar este resultado. Las causas incluyen un replay truncado (Máximo de ticks), días de datos faltantes, indicadores no soportados en el plan, gates de fidelidad vencidos, o un plan construido solo con actores de tier SCREENING.',
    allowed: 'Inspeccionar y depurar.',
    forbidden: 'No promover. No afirmar que hay edge. Arreglá la causa y volvé a correr.',
  },
  BLOCKED: {
    severity: 'danger',
    headline: 'El run no puede producir un resultado usable',
    meaning:
      'O el modo de ejecución no está implementado, o un gate de fidelidad / chequeo de paridad falló de plano.',
    allowed: 'Leer los gates que fallaron y arreglar la configuración.',
    forbidden: 'Todo lo demás.',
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
      resultClass: 'EXPERIMENTAL',
      certain: true,
      reasons: ['Replay L2 EXPERIMENTAL, solo backtest de sensibilidad: no se puede promover ni usar para paper o live.'],
      demotionRisks: [],
    }
  }

  if (cfg.cacheMode === 'nautilus_native') {
    reasons.push('El cache de Cribado está activado, así que el motor siempre etiqueta el resultado como SCREENING.')
    if (cfg.executionMode !== 'compat_fixed_slippage') {
      reasons.push('El Cribado requiere Modo de ejecución = Replay compat; el run sería rechazado.')
    }
    return { resultClass: 'SCREENING', certain: true, reasons, demotionRisks: [] }
  }

  if (cfg.executionMode === 'compat_fixed_slippage') {
    reasons.push('Los fills del TradeSimulator nunca se certifican, así que el resultado siempre es COMPAT.')
    return { resultClass: 'COMPAT', certain: true, reasons, demotionRisks: [] }
  }

  // nautilus_trade_fill, fresh replay — the only path to VALIDATED.
  const demoted: string[] = []

  if (cfg.maxTicks != null && cfg.maxTicks > 0) {
    demoted.push(`El Máximo de ticks = ${cfg.maxTicks} trunca el replay, lo que fuerza EXPERIMENTAL.`)
  }
  if (cfg.daysMissing && cfg.daysMissing.length > 0) {
    const n = cfg.daysMissing.length
    demoted.push(
      `${n} día${n === 1 ? '' : 's'} de este rango no ${n === 1 ? 'tiene' : 'tienen'} aggTrades en disco, lo que fuerza EXPERIMENTAL.`,
    )
  }

  if (demoted.length > 0) {
    // FIX-6: even an already-demoted EXPERIMENTAL native run can be dragged to
    // BLOCKED by the parity override. When parity is on, this is NOT certain.
    const experimentalRisks: string[] = []
    if (cfg.parityReport) {
      experimentalRisks.push(
        'El reporte de paridad está activado: si los fills nativos y compat divergen, el resultado baja a BLOCKED.',
      )
    }
    return {
      resultClass: 'EXPERIMENTAL',
      certain: experimentalRisks.length === 0,
      reasons: demoted,
      demotionRisks: experimentalRisks,
    }
  }

  reasons.push('Replay fresco tick a tick con fills nativos — la única configuración que puede llegar a VALIDATED.')

  // FIX-1c: coverage could not be verified — missing days cannot be ruled out.
  if (cfg.coverageKnown === false) {
    demotionRisks.push(
      'La cobertura de datos es desconocida (no se pudo cargar la lista de días), así que no se pueden descartar días faltantes.',
    )
  }

  if (cfg.plannerMode === 'warn') {
    demotionRisks.push(
      'Si la estrategia usa un indicador que no tiene actor de Nautilus, el Modo del planner "warn" deja correr el run pero baja el resultado a EXPERIMENTAL.',
    )
  }
  if (cfg.plannerMode === 'compat') {
    demotionRisks.push(
      'El Modo del planner "compat" silencia los errores de indicadores no soportados. Esas condiciones se leen como sin-valor mientras el run igual parece limpio.',
    )
  }
  demotionRisks.push(
    'El resultado baja a EXPERIMENTAL si los gates de fidelidad están vencidos o nunca se corrieron.',
  )
  demotionRisks.push(
    'El resultado baja a EXPERIMENTAL si el plan de actores contiene actores de profundidad de tier SCREENING, que no son promovibles.',
  )
  if (cfg.legacyBarExits) {
    reasons.push(
      'Los exits legacy por vela están activados: el SL/TP se resuelve al cierre de vela de 5 minutos en vez del orden intrabar de los ticks.',
    )
  }
  if (cfg.parityReport) {
    demotionRisks.push(
      'El reporte de paridad está activado: si los fills nativos y compat divergen, el resultado baja a BLOCKED.',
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
    reason: 'Los fills nativos ejecutan contra ticks reales, así que este valor se ignora.',
  }
}

/** Maker fees only bite when a resting TP LIMIT can fill as maker. */
export function makerFeeRelevance(
  cfg: Pick<DoctrineConfig, 'executionMode' | 'legacyBarExits'>,
): FieldRelevance {
  if (cfg.executionMode === 'nautilus_trade_fill' && !cfg.legacyBarExits) return { active: true }
  return {
    active: false,
    reason: 'Solo los exits bracket nativos pueden llenar un take-profit como maker. Cualquier otro exit es una orden market taker.',
  }
}

/** Latency is modelled on the fresh replay venue only. */
export function latencyRelevance(cfg: Pick<DoctrineConfig, 'cacheMode'>): FieldRelevance {
  if (cfg.cacheMode === 'none') return { active: true }
  return {
    active: false,
    reason: 'El cache de Cribado no reproduce ningún venue, así que la latencia no se puede modelar.',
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
    for (const [field, value, label] of [
      ['l2ManifestPath', cfg.l2ManifestPath, 'Manifest L2'],
      ['l2AuthorityPath', cfg.l2AuthorityPath, 'Autoridad L2'],
      ['l2ProjectId', cfg.l2ProjectId, 'Proyecto L2'],
    ] as const) {
      if (!value?.trim()) {
        problems.push({ field, severity: 'error', message: `${label} es obligatorio para el replay L2.` })
      }
    }
  }

  if (cfg.cacheMode === 'nautilus_native' && cfg.executionMode !== 'compat_fixed_slippage') {
    problems.push({
      field: 'cacheMode',
      severity: 'error',
      message:
        'El cache de Cribado solo funciona con Modo de ejecución = Replay compat. Usá el preset "Cribado" para setear ambos de una.',
    })
  }

  if (cfg.maxTicks != null && cfg.maxTicks > 0) {
    problems.push({
      field: 'maxTicks',
      severity: 'warning',
      message:
        'El Máximo de ticks trunca el replay. En un replay nativo fresco, cualquier valor acá limita el resultado a EXPERIMENTAL.',
    })
  }

  if (cfg.plannerMode === 'compat') {
    problems.push({
      field: 'plannerMode',
      severity: 'warning',
      message:
        'El Modo del planner "compat" baja los indicadores no soportados a advertencias informativas. Las condiciones sobre esos indicadores se leen en silencio como sin-valor.',
    })
  }

  if (cfg.latencyMs > 0 && cfg.cacheMode !== 'none') {
    problems.push({
      field: 'latencyMs',
      severity: 'warning',
      message: 'La latencia se ignora en el camino de Cribado — no hay venue para demorar.',
    })
  }

  if (cfg.legacyBarExits) {
    problems.push({
      field: 'legacyBarExits',
      severity: 'warning',
      message:
        'Los exits legacy por vela vuelven el SL/TP a la heurística de cierre de vela previa a ADR-0009. Usalo solo para reproducir un baseline viejo.',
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
    tagline: 'Filtro rápido — ¿siquiera dispara?',
    when: 'Tenés muchas estrategias candidatas y querés descartar las que nunca generan una señal. Minutos, no horas.',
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
    tagline: 'El run honesto, antes de paper',
    when: 'Tenés un finalista y necesitás el PnL que realmente habrías hecho. Es la única configuración que puede devolver VALIDATED.',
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
    name: 'Stress de latencia',
    tagline: '¿Qué tan optimista era ese edge?',
    when: 'Tu finalista volvió VALIDATED a latencia cero. Volvé a correrlo con un ida y vuelta realista de 50 ms y mirá cuánto del edge sobrevive.',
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
    name: 'Depurar fills',
    tagline: 'Run nativo con el chequeo de paridad activado',
    when: 'Sospechás que los motores de fills nativo y compat no coinciden. Corre un replay nativo con el chequeo de paridad ACTIVADO — si los dos divergen más allá de la tolerancia el resultado es BLOCKED en vez de confiable. Después compará contra un run compat aparte para ver dónde se separan los fills.',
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
