/**
 * RobustnessPanel — tab switch (Familia A | WFO | Scenarios) + launch forms +
 * live job lifecycle for the Paso 6 Robustness suite.
 *
 * The poll state machine, reattach-after-F5, cancel, and in-memory job
 * history all live in the shared `useRobustnessJob` hook — each tab
 * instantiates it against its own endpoint prefix + localStorage key, so the
 * three tabs no longer hand-clone a state machine. `JobLifecyclePanel` renders
 * the shared running-job chrome (spinner/elapsed/cancel), banners, and history.
 *
 * Neither WFO nor Scenarios carries a cache flag — both MUST be a fresh Replay
 * Nautilus (`nautilus_trade_fill`), never Cribado (CLAUDE.md: "Cribado NUNCA
 * para PnL/WR"); that guard is enforced server-side.
 *
 * A11y: real <label htmlFor> per input, role="tablist"/"tab"/"tabpanel" with
 * aria-selected/aria-controls, banners with role="alert"/aria-live.
 */
import { useState, type ReactNode, type InputHTMLAttributes } from 'react'
import VerdictBadge from './VerdictBadge'
import BootstrapCard from './BootstrapCard'
import OverfitStatsCard from './OverfitStatsCard'
import MonteCarloFanChart from './MonteCarloFanChart'
import WfoFoldsTable from './WfoFoldsTable'
import SensitivityHeatmap from './SensitivityHeatmap'
import ScenarioStressTable from './ScenarioStressTable'
import JobLifecyclePanel from './JobLifecyclePanel'
import { useRobustnessJob } from './useRobustnessJob'
import { formatNumber, formatPnl } from '../../utils/formatNumber'
import {
  ACCENT,
  BORDER,
  INPUT_BG,
  TEXT_PRIMARY,
  TEXT_SECONDARY,
  TEXT_MUTED,
  NEUTRAL,
} from './robustnessTheme'

// ── Client-side validation helpers ─────────────────────────────────────────
// parseInt/parseFloat both silently truncate/parse-prefix bad input
// ("2.9"→2, "-5"→-5). Validate against the TYPED STRING first so the UI never
// sends a value that differs from what the user sees.

interface Validated<T> {
  ok: boolean
  value?: T
  error?: string
}

function validateInt(raw: string, label: string, min: number): Validated<number> {
  const s = raw.trim()
  if (!/^-?\d+$/.test(s)) return { ok: false, error: `${label} debe ser un número entero` }
  const v = parseInt(s, 10)
  if (v < min) return { ok: false, error: `${label} debe ser >= ${min}` }
  return { ok: true, value: v }
}

function validateFloat(raw: string, label: string, min: number): Validated<number> {
  const s = raw.trim()
  if (!/^-?\d*\.?\d+$/.test(s)) return { ok: false, error: `${label} debe ser un número` }
  const v = parseFloat(s)
  if (Number.isNaN(v)) return { ok: false, error: `${label} debe ser un número` }
  if (v < min) return { ok: false, error: `${label} debe ser >= ${min}` }
  return { ok: true, value: v }
}

const DATE_RE = /^\d{4}-\d{2}-\d{2}$/

function validateDateRange(from: string, to: string): string | null {
  if (!DATE_RE.test(from)) return 'from debe ser una fecha (YYYY-MM-DD)'
  if (!DATE_RE.test(to)) return 'to debe ser una fecha (YYYY-MM-DD)'
  if (from > to) return 'from debe ser anterior o igual a to'
  return null
}

// ── Styles ──────────────────────────────────────────────────────────────────

const styles = {
  panel: {
    border: `1px solid ${BORDER}`,
    borderRadius: 8,
    padding: 12,
    marginBottom: 8,
  },
  title: {
    color: TEXT_SECONDARY,
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    marginBottom: 10,
  },
  tabRow: { display: 'flex', gap: 6, marginBottom: 10 },
  tabBtn: (active: boolean) => ({
    background: active ? ACCENT : INPUT_BG,
    border: '1px solid ' + (active ? ACCENT : BORDER),
    borderRadius: 4,
    color: active ? 'white' : TEXT_SECONDARY,
    fontSize: 11,
    fontWeight: 'bold' as const,
    padding: '5px 10px',
    cursor: 'pointer',
  }),
  onboard: {
    background: 'rgba(148,163,184,0.05)',
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    padding: '8px 10px',
    marginBottom: 10,
    fontSize: 10,
    color: TEXT_SECONDARY,
    lineHeight: 1.5,
  },
  onboardTitle: { color: TEXT_PRIMARY, fontWeight: 'bold' as const, fontSize: 11, marginBottom: 2 },
  onboardMeta: { color: TEXT_MUTED, fontSize: 9, marginTop: 3 },
  formRow: { display: 'flex', gap: 8, alignItems: 'center', marginBottom: 6, flexWrap: 'wrap' as const },
  field: { display: 'flex', gap: 6, alignItems: 'center' },
  label: { color: TEXT_SECONDARY, fontSize: 10 },
  input: {
    background: INPUT_BG,
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    color: TEXT_PRIMARY,
    fontSize: 11,
    padding: '4px 6px',
    width: 130,
  },
  hint: { color: TEXT_MUTED, fontSize: 9, marginTop: 2, marginBottom: 4 },
  checkGroup: { display: 'flex', gap: 12, flexWrap: 'wrap' as const, marginBottom: 6 },
  check: { display: 'flex', alignItems: 'center', gap: 4, color: TEXT_SECONDARY, fontSize: 10, cursor: 'pointer' },
  fieldError: { color: '#fca5a5', fontSize: 10, marginTop: -2, marginBottom: 4 },
  btn: {
    background: ACCENT,
    border: 'none',
    borderRadius: 4,
    color: 'white',
    fontSize: 11,
    fontWeight: 'bold' as const,
    padding: '5px 10px',
    cursor: 'pointer',
  },
  resultGrid: { display: 'flex', flexDirection: 'column' as const, gap: 10, marginTop: 10 },
  provenance: { color: TEXT_MUTED, fontSize: 10, marginTop: -4, marginBottom: 4 },
  whatifCard: { border: `1px solid ${BORDER}`, borderRadius: 8, padding: 12 },
  whatifRow: { display: 'flex', justifyContent: 'space-between' as const, fontSize: 11, marginBottom: 4 },
  notSelectedCard: {
    border: `1px dashed ${BORDER}`,
    borderRadius: 8,
    padding: 12,
    color: NEUTRAL,
    fontSize: 11,
    fontStyle: 'italic' as const,
  },
}

// ── Small building blocks ───────────────────────────────────────────────────

interface LabeledInputProps extends InputHTMLAttributes<HTMLInputElement> {
  id: string
  label: string
  width?: number
}

function LabeledInput({ id, label, width, style, ...rest }: LabeledInputProps) {
  return (
    <div style={styles.field}>
      <label htmlFor={id} style={styles.label}>{label}</label>
      <input id={id} style={{ ...styles.input, ...(width ? { width } : {}), ...style }} {...rest} />
    </div>
  )
}

function Onboarding({ title, children, meta }: { title: string; children: ReactNode; meta: string }) {
  return (
    <div style={styles.onboard}>
      <div style={styles.onboardTitle}>{title}</div>
      <div>{children}</div>
      <div style={styles.onboardMeta}>{meta}</div>
    </div>
  )
}

function NotSelectedCard({ label }: { label: string }) {
  return (
    <div className="bg-panel" style={styles.notSelectedCard}>
      {label} — no seleccionado en esta ejecución.
    </div>
  )
}

type Tab = 'familiaA' | 'wfo' | 'scenarios'

const ALL_A_ANALYSES = ['bootstrap', 'montecarlo', 'dsr', 'pbo', 'whatif'] as const
type AAnalysis = (typeof ALL_A_ANALYSES)[number]

// ── Familia A ────────────────────────────────────────────────────────────────

function FamiliaATab({ isActive = true }: { isActive?: boolean }) {
  const ctrl = useRobustnessJob({
    basePath: '/api/robustness',
    storageKey: 'rtb.robustness.familiaA.jobId',
    jobLabel: 'Robustness',
  })

  const [sourceDir, setSourceDir] = useState('')
  const [analyses, setAnalyses] = useState<Record<AAnalysis, boolean>>({
    bootstrap: true, montecarlo: true, dsr: true, pbo: true, whatif: true,
  })
  const [nTrials, setNTrials] = useState('')
  const [seed, setSeed] = useState('')
  const [nResamples, setNResamples] = useState('')
  const [nPermutations, setNPermutations] = useState('')
  const [capital, setCapital] = useState('')

  const { isRunning, busy, formError, setFormError } = ctrl
  const dsrOn = analyses.dsr

  const toggle = (k: AAnalysis) => setAnalyses((prev) => ({ ...prev, [k]: !prev[k] }))

  const handleLaunch = async () => {
    setFormError(null)
    if (!sourceDir.trim()) return setFormError('source_dir es obligatorio')

    const selected = ALL_A_ANALYSES.filter((a) => analyses[a])
    if (selected.length === 0) {
      return setFormError('Seleccione al menos un análisis para ejecutar.')
    }

    const body: Record<string, unknown> = { source_dir: sourceDir.trim() }

    // n_trials is the DSR deflation input — required ONLY when DSR runs.
    // Omitting it dishonestly inflates the Deflated Sharpe Ratio toward ~1.0,
    // so we block client-side before the API's own 422.
    if (dsrOn) {
      if (nTrials.trim() === '') {
        return setFormError('n_trials es obligatorio cuando se selecciona DSR (desinfla el Sharpe según la cantidad de trials/configs probados).')
      }
      const v = validateInt(nTrials, 'n_trials', 2)
      if (!v.ok) {
        return setFormError(
          v.error === 'n_trials debe ser >= 2'
            ? 'n_trials debe ser >= 2 (por debajo de 2 el DSR es degenerado/indefinido)'
            : v.error!,
        )
      }
      body.n_trials = v.value
    }

    // Send `analyses` only when the user narrowed the default five (keeps the
    // omit-for-all-five backward-compat contract).
    if (selected.length < ALL_A_ANALYSES.length) body.analyses = selected

    if (seed.trim() !== '') {
      const v = validateInt(seed, 'seed', 0)
      if (!v.ok) return setFormError(v.error!)
      body.seed = v.value
    }
    if (analyses.bootstrap && nResamples.trim() !== '') {
      const v = validateInt(nResamples, 'n_resamples', 1)
      if (!v.ok) return setFormError(v.error!)
      body.n_resamples = v.value
    }
    if (analyses.montecarlo && nPermutations.trim() !== '') {
      const v = validateInt(nPermutations, 'n_permutations', 1)
      if (!v.ok) return setFormError(v.error!)
      body.n_permutations = v.value
    }
    if (capital.trim() !== '') {
      const v = validateFloat(capital, 'capital', 0)
      if (!v.ok) return setFormError(v.error!)
      body.capital = v.value
    }

    await ctrl.launch(body)
  }

  const result = ctrl.result
  const analysesRun: string[] | null = result?.analyses_run ?? null
  const dsrRan = analysesRun == null || analysesRun.includes('dsr')
  const pboRan = analysesRun == null || analysesRun.includes('pbo')

  return (
    <>
      <Onboarding
        title="Familia A — Robustez estadística sobre un resultado existente"
        meta="Necesita: una carpeta de backtest terminado bajo results/. Corre en segundos (reanaliza los trades guardados, no vuelve a correr el backtest)."
      >
        Apúntelo a un backtest guardado y pone a prueba los números: ¿el edge es real o suerte? Calcula
        intervalos de confianza por bootstrap, permuta el orden de los trades (Monte Carlo), desinfla el
        Sharpe según la cantidad de configs probadas (DSR), estima la probabilidad de sobreajuste (PBO) y
        corre escenarios what-if quitando sus mejores/peores trades. Elija un subconjunto o corra los cinco.
      </Onboarding>

      <div style={styles.formRow}>
        <LabeledInput
          id="fa-source-dir"
          label="Directorio origen:"
          width={280}
          type="text"
          value={sourceDir}
          onChange={(e) => setSourceDir(e.target.value)}
          placeholder="results/momentum_long_2026-01-01_2026-06-30"
          disabled={isRunning}
        />
      </div>
      <div style={styles.hint}>
        Ruta a una carpeta de backtest terminado, relativa a la raíz <code>results/</code> del proyecto
        (se rechazan rutas fuera de ella).
      </div>

      <fieldset style={{ border: 'none', padding: 0, margin: 0 }}>
        <legend style={styles.label}>Análisis:</legend>
        <div style={styles.checkGroup}>
          {([
            ['bootstrap', 'Bootstrap CI'],
            ['montecarlo', 'Monte Carlo'],
            ['dsr', 'DSR'],
            ['pbo', 'PBO'],
            ['whatif', 'What-if'],
          ] as [AAnalysis, string][]).map(([key, lbl]) => (
            <label key={key} style={styles.check}>
              <input
                type="checkbox"
                checked={analyses[key]}
                onChange={() => toggle(key)}
                disabled={isRunning}
              />
              {lbl}
            </label>
          ))}
        </div>
      </fieldset>

      <div style={styles.formRow}>
        <LabeledInput
          id="fa-n-trials"
          label="N trials:"
          type="number"
          value={nTrials}
          onChange={(e) => setNTrials(e.target.value)}
          placeholder={dsrOn ? 'obligatorio' : 'n/d (DSR off)'}
          disabled={isRunning || !dsrOn}
        />
        <LabeledInput
          id="fa-seed"
          label="Seed:"
          type="number"
          value={seed}
          onChange={(e) => setSeed(e.target.value)}
          placeholder="42"
          disabled={isRunning}
        />
      </div>
      {dsrOn && (
        <div style={styles.hint}>
          n_trials = cuántas estrategias/configs probó antes de esta. El DSR lo usa para desinflar el
          Sharpe; por debajo de 2 queda indefinido.
        </div>
      )}

      <div style={styles.formRow}>
        <LabeledInput
          id="fa-n-resamples"
          label="N remuestreos:"
          type="number"
          value={nResamples}
          onChange={(e) => setNResamples(e.target.value)}
          placeholder="10000"
          disabled={isRunning || !analyses.bootstrap}
        />
        <LabeledInput
          id="fa-n-permutations"
          label="N permutaciones:"
          type="number"
          value={nPermutations}
          onChange={(e) => setNPermutations(e.target.value)}
          placeholder="10000"
          disabled={isRunning || !analyses.montecarlo}
        />
      </div>

      <div style={styles.formRow}>
        <LabeledInput
          id="fa-capital"
          label="Capital:"
          type="number"
          value={capital}
          onChange={(e) => setCapital(e.target.value)}
          placeholder="opcional"
          disabled={isRunning}
        />
      </div>

      {formError && <div style={styles.fieldError} role="alert">{formError}</div>}

      <div style={styles.formRow}>
        <button style={styles.btn} onClick={handleLaunch} disabled={busy || isRunning}>
          Ejecutar
        </button>
      </div>

      <JobLifecyclePanel ctrl={ctrl} metaKey="source_dir" />

      {result && (
        <div style={styles.resultGrid}>
          {result.run && (result.run.exit_model || result.run.execution_mode || result.run.validation_status) && (
            <div style={styles.provenance}>
              exit_model: {result.run.exit_model || 'N/A'} · execution_mode: {result.run.execution_mode || 'N/A'} ·
              {' '}validation_status: {result.run.validation_status || 'N/A'}
            </div>
          )}

          {result.bootstrap ? (
            <BootstrapCard bootstrap={result.bootstrap} />
          ) : (
            analysesRun && !analysesRun.includes('bootstrap') && <NotSelectedCard label="Bootstrap CI" />
          )}

          {result.overfit_stats ? (
            <>
              {dsrRan && pboRan && (
                <VerdictBadge
                  dsr={result.overfit_stats?.dsr ?? null}
                  pbo={result.overfit_stats?.pbo ?? null}
                />
              )}
              <OverfitStatsCard overfitStats={result.overfit_stats} analysesRun={analysesRun} />
            </>
          ) : (
            <NotSelectedCard label="Estadísticos de sobreajuste (DSR / PBO)" />
          )}

          {result.montecarlo ? (
            // Only mount the Recharts chart while this tab is visible. Tabs stay
            // MOUNTED via CSS display:none (so long jobs survive tab switches),
            // but a Recharts ResponsiveContainer in a display:none parent measures
            // 0x0 and logs "width/height should be > 0" warnings. Gating on
            // isActive keeps the console clean and avoids a 0x0 first paint.
            isActive ? <MonteCarloFanChart montecarlo={result.montecarlo} /> : null
          ) : (
            analysesRun && !analysesRun.includes('montecarlo') && <NotSelectedCard label="Monte Carlo" />
          )}

          {result.whatif ? (
            <div className="bg-panel" style={styles.whatifCard}>
              <div style={styles.title}>Resumen What-If</div>
              <div style={styles.whatifRow}>
                <span style={{ color: TEXT_MUTED }}>PnL neto base</span>
                <span style={{ color: TEXT_PRIMARY }}>{formatPnl(result.whatif.baseline_pnl_net)}</span>
              </div>
              <div style={styles.whatifRow}>
                <span style={{ color: TEXT_MUTED }}>Sin el peor trade</span>
                <span style={{ color: TEXT_PRIMARY }}>{formatPnl(result.whatif.ex_worst_trade_pnl)}</span>
              </div>
              <div style={styles.whatifRow}>
                <span style={{ color: TEXT_MUTED }}>Sin el mejor trade</span>
                <span style={{ color: TEXT_PRIMARY }}>{formatPnl(result.whatif.ex_best_trade_pnl)}</span>
              </div>
              <div style={styles.whatifRow}>
                <span style={{ color: TEXT_MUTED }}>Fee alto (x{formatNumber(result.whatif.high_fee_multiplier, 1)})</span>
                <span style={{ color: TEXT_PRIMARY }}>{formatPnl(result.whatif.high_fee_pnl)}</span>
              </div>
              <div style={styles.whatifRow}>
                <span style={{ color: TEXT_MUTED }}>Señal perdida</span>
                <span style={{ color: TEXT_PRIMARY }}>{formatPnl(result.whatif.missed_signal_pnl)}</span>
              </div>
            </div>
          ) : (
            analysesRun && !analysesRun.includes('whatif') && <NotSelectedCard label="What-if" />
          )}
        </div>
      )}
    </>
  )
}

// ── WFO ──────────────────────────────────────────────────────────────────────

function WfoTab() {
  const ctrl = useRobustnessJob({
    basePath: '/api/robustness/wfo',
    storageKey: 'rtb.robustness.wfo.jobId',
    jobLabel: 'WFO',
  })

  const [strategy, setStrategy] = useState('')
  const [fromDate, setFromDate] = useState('')
  const [toDate, setToDate] = useState('')
  const [kFolds, setKFolds] = useState('')
  const [isDays, setIsDays] = useState('')
  const [oosDays, setOosDays] = useState('')
  const [purgeDays, setPurgeDays] = useState('')
  const [embargoDays, setEmbargoDays] = useState('')
  const [capital, setCapital] = useState('')
  const [leverage, setLeverage] = useState('')
  const [slippagePct, setSlippagePct] = useState('')
  const [feesPct, setFeesPct] = useState('')
  const [optimize, setOptimize] = useState(false)
  const [nTrials, setNTrials] = useState('')
  const [fitnessMetric, setFitnessMetric] = useState('sharpe_ratio')
  const [minTrades, setMinTrades] = useState('')
  const [seed, setSeed] = useState('')

  const { isRunning, busy, formError, setFormError } = ctrl

  const handleLaunch = async () => {
    setFormError(null)
    if (!strategy.trim()) return setFormError('strategy es obligatorio')
    if (!fromDate.trim()) return setFormError('from es obligatorio')
    if (!toDate.trim()) return setFormError('to es obligatorio')
    const dateErr = validateDateRange(fromDate.trim(), toDate.trim())
    if (dateErr) return setFormError(dateErr)

    const body: Record<string, unknown> = {
      strategy: strategy.trim(),
      from: fromDate.trim(),
      to: toDate.trim(),
    }

    const intFields: [string, string, string, (v: number) => void][] = [
      [kFolds, 'k_folds', 'k_folds', (v) => (body.k_folds = v)],
      [isDays, 'is_days', 'is_days', (v) => (body.is_days = v)],
      [oosDays, 'oos_days', 'oos_days', (v) => (body.oos_days = v)],
      [purgeDays, 'purge_days', 'purge_days', (v) => (body.purge_days = v)],
      [embargoDays, 'embargo_days', 'embargo_days', (v) => (body.embargo_days = v)],
      [seed, 'seed', 'seed', (v) => (body.seed = v)],
    ]
    for (const [raw, label, , set] of intFields) {
      if (raw.trim() === '') continue
      const min = label === 'seed' ? 0 : 1
      const v = validateInt(raw, label, min)
      if (!v.ok) return setFormError(v.error!)
      set(v.value!)
    }

    if (leverage.trim() !== '') {
      const v = validateInt(leverage, 'leverage', 1)
      if (!v.ok) return setFormError(v.error!)
      body.leverage = v.value
    }
    if (capital.trim() !== '') {
      const v = validateFloat(capital, 'capital', 0)
      if (!v.ok || v.value! <= 0) return setFormError('capital debe ser > 0')
      body.capital = v.value
    }
    if (slippagePct.trim() !== '') {
      const v = validateFloat(slippagePct, 'slippage_pct', 0)
      if (!v.ok) return setFormError(v.error!)
      body.slippage_pct = v.value
    }
    if (feesPct.trim() !== '') {
      const v = validateFloat(feesPct, 'fees_pct', 0)
      if (!v.ok) return setFormError(v.error!)
      body.fees_pct = v.value
    }

    if (optimize) {
      body.optimize = true
      if (nTrials.trim() !== '') {
        const v = validateInt(nTrials, 'n_trials', 1)
        if (!v.ok) return setFormError(v.error!)
        body.n_trials = v.value
      }
      body.fitness_metric = fitnessMetric
      if (minTrades.trim() !== '') {
        const v = validateInt(minTrades, 'min_trades', 1)
        if (!v.ok) return setFormError(v.error!)
        body.min_trades = v.value
      }
    }

    await ctrl.launch(body)
  }

  const result = ctrl.result

  return (
    <>
      <Onboarding
        title="WFO — Validación walk-forward fuera de muestra"
        meta="Necesita: un YAML de estrategia + un rango de fechas con datos descargados. Corre un replay Nautilus fresco por fold — de minutos a horas según el rango/folds."
      >
        Divide el rango en folds rodantes de in-sample/out-of-sample (con huecos de purga + embargo para
        eliminar fugas) y mide cuánto decae el edge fuera de muestra. Opcionalmente ajusta parámetros por
        fold con Optuna. Es la prueba honesta de si la estrategia generaliza hacia adelante en el tiempo.
      </Onboarding>

      <div style={styles.formRow}>
        <LabeledInput id="wfo-strategy" label="Estrategia:" type="text" value={strategy}
          onChange={(e) => setStrategy(e.target.value)} placeholder="momentum_long" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <LabeledInput id="wfo-from" label="Desde:" type="text" value={fromDate}
          onChange={(e) => setFromDate(e.target.value)} placeholder="2026-01-01" disabled={isRunning} />
        <LabeledInput id="wfo-to" label="Hasta:" type="text" value={toDate}
          onChange={(e) => setToDate(e.target.value)} placeholder="2026-06-30" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <LabeledInput id="wfo-kfolds" label="K folds:" type="number" value={kFolds}
          onChange={(e) => setKFolds(e.target.value)} placeholder="3" disabled={isRunning} />
        <LabeledInput id="wfo-isdays" label="IS días:" type="number" value={isDays}
          onChange={(e) => setIsDays(e.target.value)} placeholder="10" disabled={isRunning} />
        <LabeledInput id="wfo-oosdays" label="OOS días:" type="number" value={oosDays}
          onChange={(e) => setOosDays(e.target.value)} placeholder="5" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <LabeledInput id="wfo-purge" label="Purga días:" type="number" value={purgeDays}
          onChange={(e) => setPurgeDays(e.target.value)} placeholder="1" disabled={isRunning} />
        <LabeledInput id="wfo-embargo" label="Embargo días:" type="number" value={embargoDays}
          onChange={(e) => setEmbargoDays(e.target.value)} placeholder="1" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <LabeledInput id="wfo-capital" label="Capital:" type="number" value={capital}
          onChange={(e) => setCapital(e.target.value)} placeholder="500" disabled={isRunning} />
        <LabeledInput id="wfo-leverage" label="Leverage:" type="number" step={1} min={1} value={leverage}
          onChange={(e) => setLeverage(e.target.value)} placeholder="5" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <LabeledInput id="wfo-slippage" label="Slippage %:" type="number" value={slippagePct}
          onChange={(e) => setSlippagePct(e.target.value)} placeholder="0.01" disabled={isRunning} />
        <LabeledInput id="wfo-fees" label="Fees %:" type="number" value={feesPct}
          onChange={(e) => setFeesPct(e.target.value)} placeholder="0.055" disabled={isRunning} />
        <LabeledInput id="wfo-seed" label="Seed:" type="number" value={seed}
          onChange={(e) => setSeed(e.target.value)} placeholder="42" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <LabeledInput id="wfo-ntrials" label="N trials:" type="number" value={nTrials}
          onChange={(e) => setNTrials(e.target.value)} placeholder="30" disabled={isRunning} />
        <label style={{ ...styles.check }}>
          <input type="checkbox" checked={optimize} onChange={(e) => setOptimize(e.target.checked)} disabled={isRunning} />
          Optimizar (Optuna TPE)
        </label>
      </div>
      {optimize && (
        <>
          <div style={styles.hint}>Los ajustes de optimización solo aplican con Optuna activado:</div>
          <div style={styles.formRow}>
            <div style={styles.field}>
              <label htmlFor="wfo-fitness" style={styles.label}>Métrica de fitness:</label>
              <select
                id="wfo-fitness"
                style={{ ...styles.input, width: 150 }}
                value={fitnessMetric}
                onChange={(e) => setFitnessMetric(e.target.value)}
                disabled={isRunning}
              >
                <option value="sharpe_ratio">sharpe_ratio</option>
                <option value="profit_factor">profit_factor</option>
                <option value="calmar_ratio">calmar_ratio</option>
              </select>
            </div>
            <LabeledInput id="wfo-mintrades" label="Min trades:" type="number" value={minTrades}
              onChange={(e) => setMinTrades(e.target.value)} placeholder="5" disabled={isRunning} />
          </div>
        </>
      )}

      {formError && <div style={styles.fieldError} role="alert">{formError}</div>}

      <div style={styles.formRow}>
        <button style={styles.btn} onClick={handleLaunch} disabled={busy || isRunning}>
          Ejecutar
        </button>
      </div>

      <JobLifecyclePanel ctrl={ctrl} metaKey="strategy" />

      {result && (
        <div style={styles.resultGrid}>
          <WfoFoldsTable report={result} />
          <SensitivityHeatmap folds={result.folds} />
        </div>
      )}
    </>
  )
}

// ── Scenarios ────────────────────────────────────────────────────────────────

function ScenariosTab() {
  const ctrl = useRobustnessJob({
    basePath: '/api/robustness/scenarios',
    storageKey: 'rtb.robustness.scenarios.jobId',
    jobLabel: 'Scenario',
  })

  const [strategy, setStrategy] = useState('')
  const [fromDate, setFromDate] = useState('')
  const [toDate, setToDate] = useState('')
  const [capital, setCapital] = useState('')
  const [leverage, setLeverage] = useState('')
  const [feesPct, setFeesPct] = useState('')
  const [slippagePct, setSlippagePct] = useState('')
  const [feeMultiplier, setFeeMultiplier] = useState('')
  const [slippageMultiplier, setSlippageMultiplier] = useState('')

  const { isRunning, busy, formError, setFormError } = ctrl

  const handleLaunch = async () => {
    setFormError(null)
    if (!strategy.trim()) return setFormError('strategy es obligatorio')
    if (!fromDate.trim()) return setFormError('from es obligatorio')
    if (!toDate.trim()) return setFormError('to es obligatorio')
    const dateErr = validateDateRange(fromDate.trim(), toDate.trim())
    if (dateErr) return setFormError(dateErr)

    const body: Record<string, unknown> = {
      strategy: strategy.trim(),
      from: fromDate.trim(),
      to: toDate.trim(),
    }
    if (capital.trim() !== '') {
      const v = validateFloat(capital, 'capital', 0)
      if (!v.ok || v.value! <= 0) return setFormError('capital debe ser > 0')
      body.capital = v.value
    }
    if (leverage.trim() !== '') {
      const v = validateInt(leverage, 'leverage', 1)
      if (!v.ok) return setFormError(v.error!)
      body.leverage = v.value
    }
    if (feesPct.trim() !== '') {
      const v = validateFloat(feesPct, 'fees_pct', 0)
      if (!v.ok) return setFormError(v.error!)
      body.fees_pct = v.value
    }
    if (slippagePct.trim() !== '') {
      const v = validateFloat(slippagePct, 'slippage_pct', 0)
      if (!v.ok) return setFormError(v.error!)
      body.slippage_pct = v.value
    }
    if (feeMultiplier.trim() !== '') {
      const v = validateFloat(feeMultiplier, 'fee_multiplier', 0)
      if (!v.ok || v.value! <= 0) return setFormError('fee_multiplier debe ser > 0')
      body.fee_multiplier = v.value
    }
    if (slippageMultiplier.trim() !== '') {
      const v = validateFloat(slippageMultiplier, 'slippage_multiplier', 0)
      if (!v.ok || v.value! <= 0) return setFormError('slippage_multiplier debe ser > 0')
      body.slippage_multiplier = v.value
    }

    await ctrl.launch(body)
  }

  const result = ctrl.result

  return (
    <>
      <Onboarding
        title="Escenarios — Test de estrés de fees / slippage"
        meta="Necesita: un YAML de estrategia + un rango de fechas con datos. Corre un replay Nautilus fresco por escenario — minutos."
      >
        Vuelve a correr la estrategia bajo costos de trading más duros (fees × multiplicador, slippage ×
        multiplicador) e informa cuánto PnL sobrevive (retención). Responde: ¿el edge se mantiene cuando
        la fricción real se duplica o quintuplica, o se da vuelta a pérdida?
      </Onboarding>

      <div style={styles.formRow}>
        <LabeledInput id="scen-strategy" label="Estrategia:" type="text" value={strategy}
          onChange={(e) => setStrategy(e.target.value)} placeholder="momentum_long" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <LabeledInput id="scen-from" label="Desde:" type="text" value={fromDate}
          onChange={(e) => setFromDate(e.target.value)} placeholder="2026-01-01" disabled={isRunning} />
        <LabeledInput id="scen-to" label="Hasta:" type="text" value={toDate}
          onChange={(e) => setToDate(e.target.value)} placeholder="2026-06-30" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <LabeledInput id="scen-capital" label="Capital:" type="number" value={capital}
          onChange={(e) => setCapital(e.target.value)} placeholder="500" disabled={isRunning} />
        <LabeledInput id="scen-leverage" label="Leverage:" type="number" step={1} min={1} value={leverage}
          onChange={(e) => setLeverage(e.target.value)} placeholder="5" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <LabeledInput id="scen-fees" label="Fees %:" type="number" value={feesPct}
          onChange={(e) => setFeesPct(e.target.value)} placeholder="0.055" disabled={isRunning} />
        <LabeledInput id="scen-slippage" label="Slippage %:" type="number" value={slippagePct}
          onChange={(e) => setSlippagePct(e.target.value)} placeholder="0.01" disabled={isRunning} />
      </div>
      <div style={styles.formRow}>
        <LabeledInput id="scen-fee-mult" label="Multiplicador fee:" type="number" value={feeMultiplier}
          onChange={(e) => setFeeMultiplier(e.target.value)} placeholder="2.0" disabled={isRunning} />
        <LabeledInput id="scen-slip-mult" label="Multiplicador slippage:" type="number" value={slippageMultiplier}
          onChange={(e) => setSlippageMultiplier(e.target.value)} placeholder="5.0" disabled={isRunning} />
      </div>
      <div style={styles.hint}>
        Los multiplicadores escalan los fees/slippage base en los escenarios de estrés (p. ej. fee ×2, slippage ×5).
      </div>

      {formError && <div style={styles.fieldError} role="alert">{formError}</div>}

      <div style={styles.formRow}>
        <button style={styles.btn} onClick={handleLaunch} disabled={busy || isRunning}>
          Ejecutar
        </button>
      </div>

      <JobLifecyclePanel ctrl={ctrl} metaKey="strategy" />

      {result && (
        <div style={styles.resultGrid}>
          <ScenarioStressTable report={result} />
        </div>
      )}
    </>
  )
}

// ── Shell ────────────────────────────────────────────────────────────────────

function RobustnessPanel() {
  const [activeTab, setActiveTab] = useState<Tab>('familiaA')

  const tab = (id: Tab, label: string) => (
    <button
      role="tab"
      id={`tab-${id}`}
      aria-selected={activeTab === id}
      aria-controls={`tab-panel-${id}`}
      style={styles.tabBtn(activeTab === id)}
      onClick={() => setActiveTab(id)}
    >
      {label}
    </button>
  )

  return (
    <div className="bg-panel" style={styles.panel}>
      <div style={styles.title}>Análisis de robustez</div>

      <div style={styles.tabRow} role="tablist" aria-label="Familias de análisis de robustez">
        {tab('familiaA', 'Familia A')}
        {tab('wfo', 'WFO')}
        {tab('scenarios', 'Escenarios')}
      </div>

      {/*
        Tabs stay MOUNTED and are hidden via CSS (display:none) instead of
        conditionally rendered — unmounting a tab on switch would drop its
        job/result/form state, making a multi-hour WFO/Scenarios subprocess
        unreachable from the UI after the user tabs away and back.
      */}
      <div
        role="tabpanel"
        id="tab-panel-familiaA"
        aria-labelledby="tab-familiaA"
        data-testid="tab-panel-familiaA"
        style={{ display: activeTab === 'familiaA' ? 'block' : 'none' }}
      >
        <FamiliaATab isActive={activeTab === 'familiaA'} />
      </div>
      <div
        role="tabpanel"
        id="tab-panel-wfo"
        aria-labelledby="tab-wfo"
        data-testid="tab-panel-wfo"
        style={{ display: activeTab === 'wfo' ? 'block' : 'none' }}
      >
        <WfoTab />
      </div>
      <div
        role="tabpanel"
        id="tab-panel-scenarios"
        aria-labelledby="tab-scenarios"
        data-testid="tab-panel-scenarios"
        style={{ display: activeTab === 'scenarios' ? 'block' : 'none' }}
      >
        <ScenariosTab />
      </div>
    </div>
  )
}

export default RobustnessPanel
