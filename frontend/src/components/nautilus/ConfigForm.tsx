/**
 * ConfigForm — the entire left column of the Nautilus backtester.
 *
 * The point of this form is trust: before a single tick is replayed, the trader
 * can read exactly what class of result the current configuration can produce
 * and why. Every disabled control explains itself, every ignored field says so,
 * and the RUN button never greys out in silence.
 *
 * The component is controlled: NautilusPanel owns the `config` object so that a
 * preset applied here, or the "promote" call-to-action fired from the results
 * panel, both flow through the same single source of truth.
 */

import { useEffect, useState } from 'react'
import type { ReactNode } from 'react'
import InfoTooltip from '../InfoTooltip'
import {
  PRESETS,
  matchPreset,
  missingDays,
  predictResultClass,
  slippageRelevance,
  makerFeeRelevance,
  latencyRelevance,
  configProblems,
  RESULT_CLASS_META,
  type Preset,
  type DoctrineConfig,
  type ExecutionMode,
  type PlannerMode,
  type CacheMode,
  type Severity,
} from './nautilusDoctrine'
import {
  EXECUTION_MODE_OPTIONS,
  LIMIT_FILL_RULE_HELP,
  LIMIT_FILL_RULE_OPTIONS,
  PLANNER_MODE_OPTIONS,
  CACHE_MODE_OPTIONS,
  FIELD_HELP,
  PLANNER_MODE_INTRO,
  LADDER_INTRO,
  type OptionHelp,
} from './nautilusHelp'
import type { RunRequest, DataRange, LimitFillRule, ValidationResult } from './nautilusApi'
import { listStrategies, validateYaml } from './nautilusApi'
import { numericParamsValid } from '../../utils/numericGuards'

// ── Config shape ──────────────────────────────────────────────────────────────

export type TabId = 'saved' | 'yaml'

/**
 * The full form state. Numeric fields are kept as strings because that is what
 * an <input> holds — an empty field is "" (not NaN), and only the payload
 * builder coerces to numbers.
 */
export interface FormConfig {
  activeTab: TabId
  strategy: string
  yamlContent: string
  dateFrom: string
  dateTo: string
  capital: string
  leverage: string
  slippagePct: string
  feesPct: string
  makerFeesPct: string
  limitFillRule: LimitFillRule
  executionMode: ExecutionMode
  plannerMode: PlannerMode
  cacheMode: CacheMode
  cacheDir: string
  maxTicks: string
  legacyBarExits: boolean
  parityReport: boolean
  imbalanceWarmupDays: string
  latencyMs: string
  insertLatencyMs: string
  cancelLatencyMs: string
  l2ManifestPath: string
  l2AuthorityPath: string
  l2ProjectId: string
}

export const DEFAULT_CACHE_DIR = 'data/nautilus_indicator_cache/btcusdt_precise'

export const DEFAULT_CONFIG: FormConfig = {
  activeTab: 'saved',
  strategy: '',
  yamlContent: '',
  dateFrom: '2026-03-10',
  dateTo: '2026-03-10',
  capital: '500',
  leverage: '5',
  slippagePct: '0.01',
  feesPct: '0.055',
  makerFeesPct: '0.02',
  limitFillRule: 'cross',
  executionMode: 'nautilus_trade_fill',
  plannerMode: 'warn',
  cacheMode: 'none',
  cacheDir: '',
  maxTicks: '',
  legacyBarExits: false,
  parityReport: false,
  imbalanceWarmupDays: '',
  latencyMs: '0',
  insertLatencyMs: '0',
  cancelLatencyMs: '0',
  l2ManifestPath: '',
  l2AuthorityPath: '',
  l2ProjectId: '',
}

/** Reduce the form to the subset the doctrine reasons about. */
export function toDoctrine(
  cfg: FormConfig,
  daysMissing: string[],
  coverageKnown = true,
): DoctrineConfig {
  const ticks = cfg.maxTicks.trim() === '' ? null : parseInt(cfg.maxTicks, 10)
  const warmup = cfg.imbalanceWarmupDays.trim() === '' ? 0 : parseInt(cfg.imbalanceWarmupDays, 10) || 0
  return {
    executionMode: cfg.executionMode,
    plannerMode: cfg.plannerMode,
    cacheMode: cfg.cacheMode,
    maxTicks: Number.isFinite(ticks as number) ? (ticks as number) : null,
    latencyMs: parseFloat(cfg.latencyMs) || 0,
    legacyBarExits: cfg.legacyBarExits,
    parityReport: cfg.parityReport,
    daysMissing,
    coverageKnown,
    insertLatencyMs: parseFloat(cfg.insertLatencyMs) || 0,
    cancelLatencyMs: parseFloat(cfg.cancelLatencyMs) || 0,
    imbalanceWarmupDays: warmup,
    l2ManifestPath: cfg.l2ManifestPath,
    l2AuthorityPath: cfg.l2AuthorityPath,
    l2ProjectId: cfg.l2ProjectId,
  }
}

/** Apply a promotion-ladder preset without touching strategy/date/param fields. */
export function applyPreset(cfg: FormConfig, preset: Preset): FormConfig {
  return {
    ...cfg,
    executionMode: preset.config.executionMode,
    limitFillRule: DEFAULT_CONFIG.limitFillRule,
    plannerMode: preset.config.plannerMode,
    cacheMode: preset.config.cacheMode,
    maxTicks: preset.config.maxTicks == null ? '' : String(preset.config.maxTicks),
    latencyMs: String(preset.config.latencyMs),
    legacyBarExits: preset.config.legacyBarExits,
    parityReport: preset.config.parityReport,
    // FIX-8: a preset is a known state — reset ALL fidelity-vs-baseline knobs so a
    // leftover insert/cancel latency or warmup can't survive an apply. Maker fee is
    // intentionally left untouched (it is a user economic input, not a baseline knob).
    insertLatencyMs: String(preset.config.insertLatencyMs),
    cancelLatencyMs: String(preset.config.cancelLatencyMs),
    imbalanceWarmupDays:
      preset.config.imbalanceWarmupDays > 0 ? String(preset.config.imbalanceWarmupDays) : '',
    cacheDir: preset.config.cacheMode === 'nautilus_native' ? DEFAULT_CACHE_DIR : '',
  }
}

function showsLimitFillRule(cfg: FormConfig): boolean {
  return cfg.executionMode === 'nautilus_trade_fill' && cfg.cacheMode === 'none'
}

/** Build the typed request body the backend expects. */
export function buildRunRequest(cfg: FormConfig): RunRequest {
  const ticks = cfg.maxTicks.trim() === '' ? null : parseInt(cfg.maxTicks, 10)
  const body: RunRequest = {
    date_from: cfg.dateFrom,
    date_to: cfg.dateTo,
    capital: parseFloat(cfg.capital),
    leverage: parseInt(cfg.leverage, 10),
    slippage_pct: parseFloat(cfg.slippagePct),
    fees_pct: parseFloat(cfg.feesPct),
    execution_mode: cfg.executionMode,
    planner_mode: cfg.plannerMode,
    max_ticks: ticks,
    cache_mode: cfg.cacheMode,
    legacy_bar_exits: cfg.legacyBarExits,
    parity_report: cfg.parityReport,
    maker_fees_pct: parseFloat(cfg.makerFeesPct) || 0,
    latency_ms: parseFloat(cfg.latencyMs) || 0,
    insert_latency_ms: parseFloat(cfg.insertLatencyMs) || 0,
    cancel_latency_ms: parseFloat(cfg.cancelLatencyMs) || 0,
    imbalance_warmup_days:
      cfg.imbalanceWarmupDays.trim() === '' ? 0 : parseInt(cfg.imbalanceWarmupDays, 10) || 0,
  }
  if (cfg.executionMode === 'nautilus_l2_fill') {
    body.l2_manifest_path = cfg.l2ManifestPath.trim()
    body.l2_authority_path = cfg.l2AuthorityPath.trim()
    body.l2_project_id = cfg.l2ProjectId.trim()
  } else if (cfg.activeTab === 'saved') body.strategy = cfg.strategy
  else body.yaml_content = cfg.yamlContent
  if (showsLimitFillRule(cfg)) body.limit_fill_rule = cfg.limitFillRule
  if (cfg.cacheMode === 'nautilus_native' && cfg.cacheDir.trim()) {
    body.cache_dir = cfg.cacheDir.trim()
  }
  return body
}

/** Every numeric field that is filled in but not a usable number. */
function numericFieldIssues(cfg: FormConfig): string[] {
  const out: string[] = []
  const check = (raw: string, name: string, min: number, int = false) => {
    if (raw.trim() === '') return
    const n = int ? parseInt(raw, 10) : parseFloat(raw)
    if (!Number.isFinite(n) || n < min) out.push(`${name} debe ser un número de al menos ${min}.`)
  }
  check(cfg.makerFeesPct, 'La comisión maker', 0)
  check(cfg.maxTicks, 'El Máximo de ticks', 1, true)
  check(cfg.latencyMs, 'La latencia', 0)
  check(cfg.insertLatencyMs, 'La latencia extra de envío', 0)
  check(cfg.cancelLatencyMs, 'La latencia extra de cancelación', 0)
  check(cfg.imbalanceWarmupDays, 'El warmup de imbalance', 0, true)
  // FIX-11: numericParamsValid accepts a fractional leverage (parseFloat), but
  // buildRunRequest sends parseInt — "5.9" would silently become 5. Reject it.
  if (cfg.leverage.trim() !== '') {
    const lev = parseFloat(cfg.leverage)
    if (Number.isFinite(lev) && !Number.isInteger(lev)) out.push('El apalancamiento debe ser un número entero.')
  }
  return out
}

// ── Shared style helpers (tokens only) ─────────────────────────────────────────

const MONO = 'var(--font-mono)'

const SEV_COLOR: Record<Severity, string> = {
  ok: 'var(--color-positive)',
  info: 'var(--color-info)',
  warn: 'var(--color-warning)',
  danger: 'var(--color-negative)',
}

const inputStyle: React.CSSProperties = {
  background: 'var(--color-bg)',
  border: '1px solid var(--color-border)',
  borderRadius: 4,
  color: 'var(--color-text)',
  padding: '4px 8px',
  fontFamily: MONO,
  fontSize: 12,
  width: '100%',
  boxSizing: 'border-box',
}

const labelStyle: React.CSSProperties = {
  display: 'flex',
  alignItems: 'center',
  gap: 5,
  color: 'var(--color-text-secondary)',
  marginBottom: 3,
  fontSize: 11,
}

function SectionHeader({ children }: { children: ReactNode }) {
  return (
    <div
      style={{
        marginTop: 12,
        marginBottom: 6,
        paddingBottom: 3,
        borderBottom: '1px solid var(--color-border)',
        color: 'var(--color-text-secondary)',
        fontSize: 11,
        letterSpacing: '0.06em',
      }}
    >
      {children}
    </div>
  )
}

function Badge({ tone, children }: { tone: string; children: ReactNode }) {
  return (
    <span
      style={{
        display: 'inline-block',
        padding: '2px 7px',
        borderRadius: 4,
        border: `1px solid ${tone}`,
        color: tone,
        fontSize: 10,
        fontWeight: 'bold',
        letterSpacing: '0.05em',
      }}
    >
      {children}
    </span>
  )
}

function Callout({
  tone,
  children,
}: {
  tone: 'warn' | 'danger' | 'info'
  children: ReactNode
}) {
  const color =
    tone === 'danger'
      ? 'var(--color-negative)'
      : tone === 'warn'
        ? 'var(--color-warning)'
        : 'var(--color-info)'
  return (
    <div
      style={{
        marginTop: 8,
        padding: '6px 9px',
        borderRadius: 4,
        border: `1px solid ${color}`,
        color,
        fontSize: 10,
        lineHeight: 1.5,
        whiteSpace: 'pre-wrap',
      }}
    >
      {children}
    </div>
  )
}

/** A select whose selected option carries help text (summary + tooltip). */
function HelpSelect<T extends string>({
  title,
  value,
  onChange,
  options,
  disabled,
  intro,
}: {
  title: string
  value: T
  onChange: (v: T) => void
  options: Record<T, OptionHelp>
  disabled: boolean
  intro?: ReactNode
}) {
  const selected = options[value]
  return (
    <div>
      {intro && (
        <div style={{ color: 'var(--color-text-muted)', fontSize: 10, lineHeight: 1.5, marginBottom: 5 }}>
          {intro}
        </div>
      )}
      <div style={labelStyle}>
        <span>{title}</span>
        <InfoTooltip
          content={
            <div style={{ color: 'var(--color-text)', lineHeight: 1.55 }}>
              <div style={{ marginBottom: 6 }}>{selected.detail}</div>
              <div style={{ color: 'var(--color-text-secondary)' }}>
                <strong>Elegí esto cuando:</strong> {selected.pickWhen}
              </div>
            </div>
          }
        />
      </div>
      <select
        aria-label={title}
        value={value}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value as T)}
        style={{ ...inputStyle, cursor: disabled ? 'not-allowed' : 'pointer' }}
      >
        {(Object.values(options) as OptionHelp[]).map((opt) => (
          <option key={opt.value} value={opt.value} disabled={opt.disabled}>
            {opt.label}
            {opt.disabled ? ' — no disponible' : ''}
          </option>
        ))}
      </select>
      <div style={{ color: 'var(--color-text-muted)', fontSize: 10, marginTop: 3, lineHeight: 1.4 }}>
        {selected.summary}
      </div>
    </div>
  )
}

/** A numeric field that can dim + explain itself when the mode ignores it. */
function NumberField({
  helpKey,
  value,
  onChange,
  disabled,
  inactive,
  min,
  step,
  placeholder,
}: {
  helpKey: keyof typeof FIELD_HELP
  value: string
  onChange: (v: string) => void
  disabled: boolean
  inactive?: { active: boolean; reason?: string }
  min?: string
  step?: string
  placeholder?: string
}) {
  const help = FIELD_HELP[helpKey]
  const dead = inactive && !inactive.active
  return (
    <div>
      <div style={labelStyle}>
        <span>{help.title}</span>
        <InfoTooltip
          content={
            <div style={{ color: 'var(--color-text)', lineHeight: 1.55 }}>
              <div style={{ marginBottom: 6 }}>{help.detail}</div>
              <div style={{ color: 'var(--color-text-secondary)' }}>
                <strong>Ponelo cuando:</strong> {help.pickWhen}
              </div>
            </div>
          }
        />
      </div>
      <input
        type="number"
        value={value}
        min={min}
        step={step}
        placeholder={placeholder}
        disabled={disabled || dead}
        onChange={(e) => onChange(e.target.value)}
        style={{ ...inputStyle, opacity: dead ? 0.45 : 1 }}
      />
      {dead && inactive?.reason && (
        <div style={{ color: 'var(--color-text-muted)', fontSize: 10, marginTop: 3, lineHeight: 1.4 }}>
          {inactive.reason}
        </div>
      )}
    </div>
  )
}

// ── Props ──────────────────────────────────────────────────────────────────────

interface ConfigFormProps {
  config: FormConfig
  onChange: (patch: Partial<FormConfig>) => void
  onRun: (payload: RunRequest) => void
  onCancel: () => void
  isRunning: boolean
  launching: boolean
  dataRange: DataRange | null
  /**
   * Whether the data-coverage day list was successfully loaded. When false the
   * trust preview cannot rule out missing days (FIX-1). Defaults to true.
   */
  coverageKnown?: boolean
  launchError: string | null
}

// ── Component ────────────────────────────────────────────────────────────────

export default function ConfigForm({
  config,
  onChange,
  onRun,
  onCancel,
  isRunning,
  launching,
  dataRange,
  coverageKnown = true,
  launchError,
}: ConfigFormProps) {
  const [strategies, setStrategies] = useState<string[]>([])
  const [validationResult, setValidationResult] = useState<ValidationResult | null>(null)
  const [validating, setValidating] = useState(false)
  const [clipboardError, setClipboardError] = useState<string | null>(null)

  // Load saved strategies once.
  useEffect(() => {
    let cancelled = false
    listStrategies()
      .then((list) => {
        if (cancelled) return
        setStrategies(list)
        if (list.length > 0 && !config.strategy) onChange({ strategy: list[0] })
      })
      .catch(() => {})
    return () => {
      cancelled = true
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // ── Derived doctrine state ────────────────────────────────────────────────
  const daysMissing = missingDays(config.dateFrom, config.dateTo, dataRange?.days || [])
  const doctrine = toDoctrine(config, daysMissing, coverageKnown)
  const prediction = predictResultClass(doctrine)
  const meta = RESULT_CLASS_META[prediction.resultClass]
  const activePreset = matchPreset(doctrine)
  const problems = configProblems(doctrine)
  const problemErrors = problems.filter((p) => p.severity === 'error')
  const problemWarnings = problems.filter((p) => p.severity === 'warning')

  const slip = slippageRelevance(doctrine)
  const makerFee = makerFeeRelevance(doctrine)
  const latency = latencyRelevance(doctrine)

  const dateRangeInverted =
    Boolean(config.dateFrom) && Boolean(config.dateTo) && config.dateFrom > config.dateTo
  const numericOk = numericParamsValid({
    capital: config.capital,
    leverage: config.leverage,
    slippagePct: config.slippagePct,
    feesPct: config.feesPct,
  })
  const numericIssues = numericFieldIssues(config)

  // ── RUN readiness: every reason gathered as a sentence ────────────────────
  const runReasons: string[] = []
  if (launching) runReasons.push('Ya hay un lanzamiento en curso.')
  if (isRunning) runReasons.push('Ya hay un backtest corriendo.')
  if (config.executionMode !== 'nautilus_l2_fill') {
    if (config.activeTab === 'saved' && !config.strategy) runReasons.push('Elegí una estrategia guardada.')
    if (config.activeTab === 'yaml' && !config.yamlContent.trim())
      runReasons.push('Pegá una estrategia YAML en el editor.')
    if (config.activeTab === 'yaml' && config.yamlContent.trim() && !validationResult)
      runReasons.push('Validá el YAML antes de correr.')
    if (config.activeTab === 'yaml' && validationResult && !validationResult.valid)
      runReasons.push('El YAML es inválido — arreglá los errores listados arriba.')
  }
  if (!numericOk)
    runReasons.push('Capital, apalancamiento, slippage y comisión taker tienen que ser todos números válidos no negativos.')
  // FIX-9: an empty maker fee is coerced to 0 in buildRunRequest → free TP fills →
  // inflated PnL. Block RUN with a named reason instead of silently sending 0.
  if (config.makerFeesPct.trim() === '') runReasons.push('La comisión maker está vacía.')
  if (dateRangeInverted) runReasons.push('"Desde" tiene que ser igual o anterior a "Hasta".')
  for (const issue of numericIssues) runReasons.push(issue)
  for (const err of problemErrors) runReasons.push(err.message)

  const runDisabled = runReasons.length > 0

  // ── YAML editor actions ───────────────────────────────────────────────────
  const handlePaste = () => {
    setClipboardError(null)
    navigator.clipboard
      .readText()
      .then((text) => {
        onChange({ yamlContent: text })
        setValidationResult(null)
      })
      .catch(() => setClipboardError('Falló la lectura del portapapeles — pegá manualmente en el editor.'))
  }
  const handleCopy = () => {
    if (config.yamlContent) navigator.clipboard.writeText(config.yamlContent).catch(() => {})
  }
  const handleClear = () => {
    onChange({ yamlContent: '' })
    setValidationResult(null)
  }
  const handleValidate = async () => {
    if (!config.yamlContent.trim()) return
    setValidating(true)
    setValidationResult(null)
    try {
      const data = await validateYaml(config.yamlContent)
      setValidationResult(data)
    } catch (e) {
      setValidationResult({
        valid: false,
        errors: [`La validación falló: ${(e as Error).message}`],
        warnings: [],
        strategy_name: null,
      })
    } finally {
      setValidating(false)
    }
  }

  const handleRunClick = () => {
    if (runDisabled) return
    onRun(buildRunRequest(config))
  }

  const smallBtn = (tone: string): React.CSSProperties => ({
    padding: '3px 10px',
    borderRadius: 4,
    border: `1px solid ${tone}`,
    background: 'transparent',
    color: tone,
    fontFamily: MONO,
    fontSize: 11,
    cursor: 'pointer',
    letterSpacing: '0.05em',
  })

  return (
    <div style={{ fontFamily: MONO, fontSize: 12, color: 'var(--color-text)' }}>
      {/* ── Onboarding: the promotion ladder, explained once ────────────── */}
      <details style={{ marginBottom: 8 }}>
        <summary
          style={{
            cursor: 'pointer',
            userSelect: 'none',
            color: 'var(--color-text-secondary)',
            fontSize: 11,
            letterSpacing: '0.06em',
          }}
        >
          ¿Qué estoy viendo?
        </summary>
        <div
          style={{
            marginTop: 6,
            padding: '8px 10px',
            borderRadius: 4,
            border: '1px solid var(--color-border)',
            color: 'var(--color-text-muted)',
            fontSize: 10,
            lineHeight: 1.5,
          }}
        >
          {LADDER_INTRO}
        </div>
      </details>

      {/* ── Tab bar ─────────────────────────────────────────────────────── */}
      <div style={{ display: 'flex', borderBottom: '1px solid var(--color-border)', marginBottom: 6 }}>
        {(
          [
            ['saved', 'Estrategia guardada', 'Corré una estrategia ya guardada en el servidor.'],
            ['yaml', 'YAML directo', 'Pegá YAML crudo para probar una estrategia antes de guardarla.'],
          ] as Array<[TabId, string, string]>
        ).map(([id, label, desc]) => {
          const active = config.activeTab === id
          return (
            <button
              key={id}
              onClick={() => onChange({ activeTab: id })}
              title={desc}
              style={{
                padding: '5px 12px',
                fontSize: 11,
                fontFamily: MONO,
                cursor: 'pointer',
                border: 'none',
                borderBottom: active
                  ? '2px solid var(--color-focus-ring)'
                  : '2px solid transparent',
                background: 'transparent',
                color: active ? 'var(--color-focus-ring)' : 'var(--color-text-muted)',
                fontWeight: active ? 'bold' : 'normal',
                letterSpacing: '0.05em',
                marginBottom: -1,
              }}
            >
              {label}
            </button>
          )
        })}
      </div>
      <div style={{ color: 'var(--color-text-muted)', fontSize: 10, marginBottom: 4 }}>
        {config.activeTab === 'saved'
          ? 'Corré una estrategia ya guardada en el servidor.'
          : 'Pegá YAML crudo para probar una estrategia antes de guardarla.'}
      </div>

      {/* ── Presets ─────────────────────────────────────────────────────── */}
      <SectionHeader>PRESETS</SectionHeader>
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
        {PRESETS.map((preset) => {
          const isActive = activePreset?.id === preset.id
          return (
            <button
              key={preset.id}
              onClick={() => onChange(applyPreset(config, preset))}
              disabled={isRunning}
              style={{
                textAlign: 'left',
                padding: '5px 9px',
                borderRadius: 5,
                border: isActive
                  ? '1px solid var(--color-focus-ring)'
                  : '1px solid var(--color-border)',
                background: isActive ? 'var(--color-row-alt)' : 'transparent',
                color: 'var(--color-text)',
                fontFamily: MONO,
                cursor: isRunning ? 'not-allowed' : 'pointer',
              }}
            >
              <span style={{ display: 'flex', alignItems: 'center', gap: 5 }}>
                <span style={{ fontSize: 11, fontWeight: 'bold' }}>{preset.name}</span>
                <InfoTooltip
                  content={
                    <div style={{ color: 'var(--color-text)', lineHeight: 1.55 }}>
                      <div style={{ marginBottom: 6 }}>
                        <strong>Cuándo:</strong> {preset.when}
                      </div>
                      <div style={{ color: 'var(--color-text-secondary)' }}>
                        <strong>Devuelve:</strong> {preset.yields}
                      </div>
                    </div>
                  }
                />
              </span>
              <span style={{ display: 'block', fontSize: 9, color: 'var(--color-text-muted)' }}>
                {preset.tagline}
              </span>
            </button>
          )
        })}
        <span style={{ fontSize: 10, color: 'var(--color-text-muted)' }}>
          {activePreset ? `Preset: ${activePreset.name}` : 'Configuración personalizada'}
        </span>
      </div>

      {/* ── Trust preview ───────────────────────────────────────────────── */}
      <SectionHeader>VISTA PREVIA DE CONFIANZA</SectionHeader>
      <div
        style={{
          padding: '9px 10px',
          borderRadius: 6,
          border: `1px solid ${SEV_COLOR[meta.severity]}`,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
          <Badge tone={SEV_COLOR[meta.severity]}>{prediction.resultClass}</Badge>
          <span style={{ color: 'var(--color-text)', fontSize: 11, fontWeight: 'bold' }}>
            {meta.headline}
          </span>
        </div>
        {prediction.reasons.length > 0 && (
          <ul style={{ margin: '0 0 4px', paddingLeft: 16, lineHeight: 1.5 }}>
            {prediction.reasons.map((r, i) => (
              <li key={i} style={{ color: 'var(--color-text-secondary)', fontSize: 10 }}>
                {r}
              </li>
            ))}
          </ul>
        )}
        {!prediction.certain && prediction.demotionRisks.length > 0 && (
          <>
            <div style={{ color: 'var(--color-warning)', fontSize: 10, marginTop: 4 }}>
              El motor todavía puede bajarlo en tiempo de ejecución, porque:
            </div>
            <ul style={{ margin: '2px 0 0', paddingLeft: 16, lineHeight: 1.5 }}>
              {prediction.demotionRisks.map((r, i) => (
                <li key={i} style={{ color: 'var(--color-text-muted)', fontSize: 10 }}>
                  {r}
                </li>
              ))}
            </ul>
          </>
        )}
      </div>

      {/* ── Strategy / YAML ─────────────────────────────────────────────── */}
      {config.activeTab === 'saved' ? (
        <>
          <SectionHeader>ESTRATEGIA</SectionHeader>
          <div style={labelStyle}>Estrategia</div>
          <select
            value={config.strategy}
            disabled={isRunning}
            onChange={(e) => onChange({ strategy: e.target.value })}
            style={{ ...inputStyle, cursor: isRunning ? 'not-allowed' : 'pointer' }}
          >
            {strategies.length === 0 && <option value="">Cargando…</option>}
            {strategies.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </>
      ) : (
        <>
          <SectionHeader>
            ESTRATEGIA YAML
            {validationResult && (
              <Badge tone={validationResult.valid ? 'var(--color-positive)' : 'var(--color-negative)'}>
                {validationResult.valid ? 'VÁLIDO' : 'INVÁLIDO'}
              </Badge>
            )}
          </SectionHeader>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 6 }}>
            <button style={smallBtn('var(--color-focus-ring)')} onClick={handlePaste} disabled={isRunning}>
              PEGAR
            </button>
            <button style={smallBtn('var(--color-text-secondary)')} onClick={handleCopy} disabled={!config.yamlContent}>
              COPIAR
            </button>
            <button
              style={smallBtn('var(--color-negative)')}
              onClick={handleClear}
              disabled={isRunning || !config.yamlContent}
            >
              LIMPIAR
            </button>
            <button
              style={smallBtn('var(--color-warning)')}
              onClick={handleValidate}
              disabled={isRunning || !config.yamlContent.trim() || validating}
            >
              {validating ? 'VALIDANDO…' : 'VALIDAR YAML'}
            </button>
          </div>
          <textarea
            value={config.yamlContent}
            disabled={isRunning}
            spellCheck={false}
            onChange={(e) => {
              onChange({ yamlContent: e.target.value })
              setValidationResult(null)
            }}
            placeholder={
              'name: my_strategy\ndirection: LONG\nrequired_conditions:\n  - module: general\n    indicator: vwap_position_5m\n    operator: "=="\n    value: "above"'
            }
            style={{
              ...inputStyle,
              minHeight: 170,
              resize: 'vertical',
              lineHeight: 1.5,
              opacity: isRunning ? 0.5 : 1,
            }}
          />
          {validationResult && (
            <div
              style={{
                marginTop: 6,
                padding: '6px 8px',
                borderRadius: 4,
                border: '1px solid var(--color-border)',
                maxHeight: 120,
                overflowY: 'auto',
                fontSize: 10,
              }}
            >
              {validationResult.valid && (
                <div style={{ color: 'var(--color-positive)' }}>
                  Estructura válida
                  {validationResult.strategy_name ? ` — "${validationResult.strategy_name}"` : ''}
                </div>
              )}
              {validationResult.errors?.map((e, i) => (
                <div key={`e${i}`} style={{ color: 'var(--color-negative)' }}>
                  • {e}
                </div>
              ))}
              {validationResult.warnings?.map((w, i) => (
                <div key={`w${i}`} style={{ color: 'var(--color-warning)' }}>
                  ⚠ {w}
                </div>
              ))}
              {!validationResult.valid && (
                <div style={{ color: 'var(--color-text-muted)', marginTop: 4 }}>
                  Arreglá los errores de arriba y volvé a validar antes de correr.
                </div>
              )}
            </div>
          )}
          {!validationResult && config.yamlContent.trim() && (
            <div style={{ color: 'var(--color-text-muted)', fontSize: 10, marginTop: 4 }}>
              Hacé click en VALIDAR YAML antes de correr.
            </div>
          )}
          {clipboardError && <Callout tone="warn">{clipboardError}</Callout>}
        </>
      )}

      {/* ── Date range ──────────────────────────────────────────────────── */}
      <SectionHeader>RANGO DE FECHAS</SectionHeader>
      <div style={{ display: 'flex', gap: 8 }}>
        <div style={{ flex: 1 }}>
          <div style={labelStyle}>Desde</div>
          <input
            type="date"
            value={config.dateFrom}
            min={dataRange?.min_date || undefined}
            max={dataRange?.max_date || undefined}
            disabled={isRunning}
            onChange={(e) => onChange({ dateFrom: e.target.value })}
            style={inputStyle}
          />
        </div>
        <div style={{ flex: 1 }}>
          <div style={labelStyle}>Hasta</div>
          <input
            type="date"
            value={config.dateTo}
            min={dataRange?.min_date || undefined}
            max={dataRange?.max_date || undefined}
            disabled={isRunning}
            onChange={(e) => onChange({ dateTo: e.target.value })}
            style={inputStyle}
          />
        </div>
      </div>
      {!coverageKnown ? (
        <Callout tone="warn">
          No se pudo verificar la cobertura de datos — puede que el backend no esté accesible. La vista
          previa de confianza de abajo no puede tener en cuenta datos faltantes.
        </Callout>
      ) : (
        dataRange &&
        dataRange.min_date &&
        dataRange.max_date && (
          <div style={{ color: 'var(--color-text-muted)', fontSize: 10, marginTop: 4 }}>
            Datos disponibles: {dataRange.min_date} a {dataRange.max_date} ({dataRange.available_days} días)
          </div>
        )
      )}
      {dateRangeInverted && (
        <Callout tone="danger">"Desde" debe ser igual o anterior a "Hasta" — invertí las fechas para habilitar RUN.</Callout>
      )}
      {daysMissing.length > 0 && (
        <Callout tone="warn">
          {daysMissing.length} día{daysMissing.length === 1 ? '' : 's'} de este rango{' '}
          {daysMissing.length === 1 ? 'no tiene' : 'no tienen'} aggTrades en disco (
          {daysMissing.slice(0, 4).join(', ')}
          {daysMissing.length > 4 ? `, +${daysMissing.length - 4} más` : ''}). Cualquier día faltante
          fuerza el resultado a EXPERIMENTAL.
        </Callout>
      )}

      {/* ── Parameters ──────────────────────────────────────────────────── */}
      <SectionHeader>PARÁMETROS</SectionHeader>
      <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
        <div style={{ flex: 1 }}>
          <NumberField
            helpKey="capital"
            value={config.capital}
            onChange={(v) => onChange({ capital: v })}
            disabled={isRunning}
            min="10"
            step="100"
          />
        </div>
        <div style={{ flex: 1 }}>
          <NumberField
            helpKey="leverage"
            value={config.leverage}
            onChange={(v) => onChange({ leverage: v })}
            disabled={isRunning}
            min="1"
            step="1"
          />
        </div>
      </div>
      <div style={{ display: 'flex', gap: 8, marginBottom: 8 }}>
        <div style={{ flex: 1 }}>
          <NumberField
            helpKey="feesPct"
            value={config.feesPct}
            onChange={(v) => onChange({ feesPct: v })}
            disabled={isRunning}
            min="0"
            step="0.001"
          />
        </div>
        <div style={{ flex: 1 }}>
          <NumberField
            helpKey="makerFeesPct"
            value={config.makerFeesPct}
            onChange={(v) => onChange({ makerFeesPct: v })}
            disabled={isRunning}
            inactive={makerFee}
            min="0"
            step="0.001"
          />
        </div>
      </div>
      <div style={{ display: 'flex', gap: 8 }}>
        <div style={{ flex: 1 }}>
          <NumberField
            helpKey="slippagePct"
            value={config.slippagePct}
            onChange={(v) => onChange({ slippagePct: v })}
            disabled={isRunning}
            inactive={slip}
            min="0"
            step="0.001"
          />
        </div>
        <div style={{ flex: 1 }} />
      </div>

      {showsLimitFillRule(config) && (
        <div style={{ marginTop: 8 }}>
          <HelpSelect
            title="Regla de fill LIMIT"
            value={config.limitFillRule}
            onChange={(limitFillRule) => onChange({ limitFillRule })}
            options={LIMIT_FILL_RULE_OPTIONS}
            disabled={isRunning || launching}
            intro={LIMIT_FILL_RULE_HELP}
          />
        </div>
      )}

      {/* ── Advanced ────────────────────────────────────────────────────── */}
      <details style={{ marginTop: 10 }}>
        <summary style={{ cursor: 'pointer', userSelect: 'none', color: 'var(--color-text-secondary)', fontSize: 11, letterSpacing: '0.06em' }}>
          AVANZADO
        </summary>
        <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 10 }}>
          <HelpSelect
            title="Modo de ejecución"
            value={config.executionMode}
            onChange={(v) => onChange({ executionMode: v })}
            options={EXECUTION_MODE_OPTIONS}
            disabled={isRunning}
          />
          {config.executionMode === 'nautilus_l2_fill' && (
            <div role="alert" style={{ border: '1px solid var(--color-negative)', borderRadius: 4, padding: 8, color: 'var(--color-negative)', lineHeight: 1.5 }}>
              <strong>EXPERIMENTAL — solo backtest de sensibilidad.</strong> El matching usa una cola conservadora, no prueba FIFO del exchange y no habilita promoción, paper ni live.
              <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
                <label style={{ flex: 1 }}>Manifest L2<input aria-label="Manifest L2" value={config.l2ManifestPath} disabled={isRunning} onChange={(e) => onChange({ l2ManifestPath: e.target.value })} style={inputStyle} /></label>
                <label style={{ flex: 1 }}>Autoridad L2<input aria-label="Autoridad L2" value={config.l2AuthorityPath} disabled={isRunning} onChange={(e) => onChange({ l2AuthorityPath: e.target.value })} style={inputStyle} /></label>
                <label style={{ flex: 1 }}>Proyecto L2<input aria-label="Proyecto L2" value={config.l2ProjectId} disabled={isRunning} onChange={(e) => onChange({ l2ProjectId: e.target.value })} style={inputStyle} /></label>
              </div>
            </div>
          )}
          <HelpSelect
            title="Modo del planner"
            value={config.plannerMode}
            onChange={(v) => onChange({ plannerMode: v })}
            options={PLANNER_MODE_OPTIONS}
            disabled={isRunning}
            intro={PLANNER_MODE_INTRO}
          />
          <HelpSelect
            title="Modo de cache"
            value={config.cacheMode}
            onChange={(v) =>
              onChange({
                cacheMode: v,
                cacheDir: v === 'nautilus_native' ? DEFAULT_CACHE_DIR : '',
              })
            }
            options={CACHE_MODE_OPTIONS}
            disabled={isRunning}
          />
          {config.cacheMode === 'nautilus_native' && (
            <div>
              <div style={labelStyle}>
                <span>{FIELD_HELP.cacheDir.title}</span>
                <InfoTooltip
                  content={
                    <div style={{ color: 'var(--color-text)', lineHeight: 1.55 }}>
                      <div style={{ marginBottom: 6 }}>{FIELD_HELP.cacheDir.detail}</div>
                      <div style={{ color: 'var(--color-text-secondary)' }}>
                        <strong>Ponelo cuando:</strong> {FIELD_HELP.cacheDir.pickWhen}
                      </div>
                    </div>
                  }
                />
              </div>
              <input
                type="text"
                value={config.cacheDir}
                disabled={isRunning}
                placeholder={DEFAULT_CACHE_DIR}
                onChange={(e) => onChange({ cacheDir: e.target.value })}
                style={inputStyle}
              />
            </div>
          )}
          <div style={{ display: 'flex', gap: 8 }}>
            <div style={{ flex: 1 }}>
              <NumberField
                helpKey="maxTicks"
                value={config.maxTicks}
                onChange={(v) => onChange({ maxTicks: v })}
                disabled={isRunning}
                min="1"
                placeholder="sin límite"
              />
            </div>
            <div style={{ flex: 1 }}>
              <NumberField
                helpKey="imbalanceWarmupDays"
                value={config.imbalanceWarmupDays}
                onChange={(v) => onChange({ imbalanceWarmupDays: v })}
                disabled={isRunning}
                min="0"
                placeholder="0"
              />
            </div>
          </div>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11, color: 'var(--color-text-secondary)' }}>
            <input
              type="checkbox"
              checked={config.legacyBarExits}
              disabled={isRunning}
              onChange={(e) => onChange({ legacyBarExits: e.target.checked })}
            />
            <span>{FIELD_HELP.legacyBarExits.title}</span>
            <InfoTooltip
              content={
                <div style={{ color: 'var(--color-text)', lineHeight: 1.55 }}>
                  <div style={{ marginBottom: 6 }}>{FIELD_HELP.legacyBarExits.detail}</div>
                  <div style={{ color: 'var(--color-text-secondary)' }}>
                    <strong>Ponelo cuando:</strong> {FIELD_HELP.legacyBarExits.pickWhen}
                  </div>
                </div>
              }
            />
          </label>
          <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 11, color: 'var(--color-text-secondary)' }}>
            <input
              type="checkbox"
              checked={config.parityReport}
              disabled={isRunning}
              onChange={(e) => onChange({ parityReport: e.target.checked })}
            />
            <span>{FIELD_HELP.parityReport.title}</span>
            <InfoTooltip
              content={
                <div style={{ color: 'var(--color-text)', lineHeight: 1.55 }}>
                  <div style={{ marginBottom: 6 }}>{FIELD_HELP.parityReport.detail}</div>
                  <div style={{ color: 'var(--color-text-secondary)' }}>
                    <strong>Ponelo cuando:</strong> {FIELD_HELP.parityReport.pickWhen}
                  </div>
                </div>
              }
            />
          </label>
        </div>
      </details>

      {/* ── Fidelity & stress ───────────────────────────────────────────── */}
      <details style={{ marginTop: 10 }}>
        <summary style={{ cursor: 'pointer', userSelect: 'none', color: 'var(--color-text-secondary)', fontSize: 11, letterSpacing: '0.06em' }}>
          FIDELIDAD Y STRESS
        </summary>
        <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 10 }}>
          <NumberField
            helpKey="latencyMs"
            value={config.latencyMs}
            onChange={(v) => onChange({ latencyMs: v })}
            disabled={isRunning}
            inactive={latency}
            min="0"
            step="1"
          />
          <div style={{ display: 'flex', gap: 8 }}>
            <div style={{ flex: 1 }}>
              <NumberField
                helpKey="insertLatencyMs"
                value={config.insertLatencyMs}
                onChange={(v) => onChange({ insertLatencyMs: v })}
                disabled={isRunning}
                inactive={latency}
                min="0"
                step="1"
              />
            </div>
            <div style={{ flex: 1 }}>
              <NumberField
                helpKey="cancelLatencyMs"
                value={config.cancelLatencyMs}
                onChange={(v) => onChange({ cancelLatencyMs: v })}
                disabled={isRunning}
                inactive={latency}
                min="0"
                step="1"
              />
            </div>
          </div>
        </div>
      </details>

      {/* ── Problems panel ──────────────────────────────────────────────── */}
      {(problemErrors.length > 0 || problemWarnings.length > 0) && (
        <>
          <SectionHeader>NOTAS DE CONFIGURACIÓN</SectionHeader>
          {problemErrors.map((p, i) => (
            <Callout key={`pe${i}`} tone="danger">
              {p.message}
            </Callout>
          ))}
          {problemWarnings.map((p, i) => (
            <Callout key={`pw${i}`} tone="warn">
              {p.message}
            </Callout>
          ))}
        </>
      )}

      {/* ── Run / cancel ────────────────────────────────────────────────── */}
      <button
        onClick={handleRunClick}
        disabled={runDisabled}
        style={{
          width: '100%',
          padding: '9px 0',
          borderRadius: 4,
          border: 'none',
          background: runDisabled ? 'var(--color-row-alt)' : 'var(--color-focus-ring)',
          color: runDisabled ? 'var(--color-text-muted)' : 'var(--color-bg)',
          fontFamily: MONO,
          fontSize: 12,
          fontWeight: 'bold',
          letterSpacing: '0.06em',
          cursor: runDisabled ? 'not-allowed' : 'pointer',
          marginTop: 12,
        }}
      >
        {launching ? 'LANZANDO…' : isRunning ? 'CORRIENDO…' : 'CORRER BACKTEST'}
      </button>
      {runDisabled && !isRunning && !launching && (
        <div style={{ marginTop: 6 }}>
          <div style={{ color: 'var(--color-text-muted)', fontSize: 10, marginBottom: 2 }}>
            El backtest no puede arrancar porque:
          </div>
          <ul style={{ margin: 0, paddingLeft: 16, lineHeight: 1.5 }}>
            {runReasons.map((r, i) => (
              <li key={i} style={{ color: 'var(--color-warning)', fontSize: 10 }}>
                {r}
              </li>
            ))}
          </ul>
        </div>
      )}

      {isRunning && (
        <button
          onClick={onCancel}
          style={{
            width: '100%',
            padding: '6px 0',
            borderRadius: 4,
            border: '1px solid var(--color-negative)',
            background: 'transparent',
            color: 'var(--color-negative)',
            fontFamily: MONO,
            fontSize: 11,
            cursor: 'pointer',
            letterSpacing: '0.06em',
            marginTop: 6,
          }}
        >
          CANCELAR
        </button>
      )}

      {launchError && <Callout tone="danger">{launchError}</Callout>}
    </div>
  )
}
