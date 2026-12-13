import { useEffect, useState } from 'react'
import DecimalInput from './launch/DecimalInput'
import { DEFAULT_CONFIG, useGeneratorStore } from '../../hooks/useGenerator'
import { formatNumber } from '../../utils/format'
import HelpPopover from './HelpPopover'
import FidelityRefreshPanel from './FidelityRefreshPanel'

const inputStyle = { background: '#0f172a', color: '#e2e8f0', border: '1px solid #1e293b', width: '100%', padding: 4 }

/** Secondary activity limits; the operator's explicit MIN TRADES still wins. */
export function ScreeningGateControls() {
  const gates = useGeneratorStore((s) => s.config.screening_gates) ?? DEFAULT_CONFIG.screening_gates
  const setConfig = useGeneratorStore((s) => s.setConfig)
  const controls = [
    ['min_trades_floor', 'Piso automático de operaciones', 1, undefined],
    ['min_trades_per_day', 'Mínimo automático por día', 0.05, undefined],
    ['max_trades_per_day', 'Máximo de operaciones por día', 1, undefined],
    ['min_active_bucket_pct', 'Tramos activos mínimos %', 5, 100],
  ] as const
  return <fieldset style={{ border: '1px solid #1e293b', margin: '8px 0', color: '#94a3b8' }}>
    <legend>ACTIVIDAD EN CRIBADO <HelpPopover label="Ayuda: Actividad en Cribado"><p>MIN TRADES mayor que 0 reemplaza el mínimo automático. Con 0: máximo entre piso y mínimo diario × días (redondeado hacia arriba). Cobertura sobre hasta 10 tramos de la ventana.</p></HelpPopover></legend>
    <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
      {controls.map(([key, label, step, max]) => <label key={key} style={{ flex: '1 1 150px' }}>
        {label}
        <DecimalInput  aria-label={label} min={0} max={max} step={step} style={inputStyle}
          value={key === 'min_active_bucket_pct' ? Number((gates[key] * 100).toFixed(4)) : gates[key]}
          onChange={(e) => setConfig({ screening_gates: { ...gates,
            [key]: key === 'min_trades_floor' ? Math.trunc(Number(e.target.value)) : Number(e.target.value) / (key === 'min_active_bucket_pct' ? 100 : 1) } })} />
      </label>)}
      <div style={{ flex: '1 1 150px' }}><label>
        Piso PF del Cribado (solo experimentos)
        <DecimalInput  aria-label="Piso PF del Cribado (solo experimentos)" min={0} max={1} step="any" style={inputStyle}
          allowEmpty value={gates.prefilter_min_pf ?? ''}
          onChange={(e) => {
            const { prefilter_min_pf: _previous, ...otherGates } = gates
            setConfig({ screening_gates: e.target.value === '' ? otherGates : { ...otherGates, prefilter_min_pf: Number(e.target.value) } })
          }} />
      </label></div>
    </div>
    <p>Solo prefiltra hacia Replay; nunca aprueba. <HelpPopover label="Ayuda: Piso PF del Cribado"><p>Solo permite que las casi-candidatas lleguen al Replay; nunca aprueba. La aprobación sigue requiriendo que el PF del Replay sea mayor o igual al mínimo de fitness.</p></HelpPopover></p>
  </fieldset>
}

const num = (value: unknown) => typeof value === 'number' && Number.isFinite(value)
  ? formatNumber(value, 4).replace(/,?0+$/, '') : '—'

// Use the shortest round-trippable decimal representation, including for exponential notation.
const preciseThreshold = (value: unknown) => {
  if (typeof value !== 'number' || !Number.isFinite(value)) return '—'
  const [mantissa, exponent = '0'] = String(value).split('e')
  const negative = mantissa.startsWith('-')
  const unsigned = negative ? mantissa.slice(1) : mantissa
  const [whole, fraction = ''] = unsigned.split('.')
  const digits = whole + fraction
  const point = whole.length + Number(exponent)
  const integer = point <= 0 ? '0' : digits.slice(0, point).padEnd(point, '0')
  const decimal = point <= 0 ? '0'.repeat(-point) + digits : digits.slice(point)
  return `${negative ? '-' : ''}${integer.replace(/\B(?=(\d{3})+(?!\d))/g, '.')}${decimal ? `,${decimal}` : ''}`
}

/** Effective LLM fitness thresholds (iterator defaults merged), as the approximate Cribado prefilter applies them. */
function EffectiveFitnessTargets({ targets, prefilterMinPf }: { targets: Record<string, unknown>; prefilterMinPf?: number }) {
  const rows: [string, string][] = [
    ...(prefilterMinPf == null ? [['Profit Factor mínimo', preciseThreshold(targets.min_pf)] as [string, string]] : []),
    ['Drawdown máximo %', num(targets.max_dd)],
    ['Trades mínimos', num(targets.min_trades)],
    ['Win Rate mínimo %', num(targets.min_win_rate)],
    ['Pérdidas consecutivas máx.', num(targets.max_consec_loss)],
    ['PnL promedio por trade', targets.min_avg_pnl_enabled === false ? 'desactivado' : preciseThreshold(targets.min_avg_pnl)],
    ['Estancamiento máximo %', num(targets.max_stagnation)],
    ['Payout mínimo', num(targets.min_payout)],
  ]
  return <div role="group" aria-label="Prefiltro financiero efectivo">
    <p>Prefiltro Cribado aproximado; no aprueba. <HelpPopover label="Ayuda: Prefiltro financiero efectivo"><p>Prefiltro financiero efectivo (métricas aproximadas de Cribado, no aprueba). Solo descarta candidatas; la aprobación sale de un fresh Replay Nautilus.</p></HelpPopover></p>
    {prefilterMinPf != null && <p>PF Cribado ≥ {preciseThreshold(prefilterMinPf)} (experimento); aprobación Replay PF ≥ {preciseThreshold(targets.min_pf)}</p>}
    <dl style={{ display: 'grid', gridTemplateColumns: 'auto auto', gap: '2px 12px', margin: 0 }}>
      {rows.map(([label, value]) => <div key={label} style={{ display: 'contents' }}>
        <dt>{label}</dt><dd style={{ margin: 0 }}>{value}</dd>
      </div>)}
    </dl>
  </div>
}

/** Read-only requirements check; normal launch always rechecks server readiness. */
export function LLMLaunchPreflight({ onFidelityStatusChange }: { onFidelityStatusChange?: (status: string) => void } = {}) {
  const report = useGeneratorStore((s) => s.llmPreflight)
  const check = useGeneratorStore((s) => s.preflightLLMRun)
  const loading = useGeneratorStore((s) => s.loading)
  const [lastFidelity, setLastFidelity] = useState(report?.fidelity ?? null)
  useEffect(() => { if (report?.fidelity) setLastFidelity(report.fidelity) }, [report?.fidelity])
  const fidelity = report?.fidelity ?? lastFidelity
  const money = (value: number) => formatNumber(value, 4).replace(/(,\d{2}\d?)0$/, '$1').replace(/(,\d{2})0$/, '$1')
  return <section aria-label="Requisitos de lanzamiento LLM" style={{ border: '1px solid #1e293b', padding: 8, margin: '8px 0' }}>
    <button type="button" disabled={loading} onClick={() => check?.()}>Comprobar requisitos</button><HelpPopover label="Ayuda: Comprobar requisitos"><p>Sin llamadas al modelo ni consumo de tokens. Iniciar LLM vuelve a verificar cache, proveedor y modelo antes de crear el run.</p></HelpPopover>
    {fidelity && <FidelityRefreshPanel fidelity={fidelity} onReady={check} onStatusChange={onFidelityStatusChange} />}
    {report && <div role="status">
      <p>Última comprobación: {report.ready ? 'requisitos disponibles' : 'no listo'}.</p>
      {report.design_window && report.holdout_window && <p>
        {`Diseño: ${report.design_window.date_from.slice(8, 10)}-${report.design_window.date_from.slice(5, 7)} → ${report.design_window.date_to.slice(8, 10)}-${report.design_window.date_to.slice(5, 7)} · Validación fuera de muestra: ${report.holdout_window.date_from.slice(8, 10)}-${report.holdout_window.date_from.slice(5, 7)} → ${report.holdout_window.date_to.slice(8, 10)}-${report.holdout_window.date_to.slice(5, 7)}`}
      </p>}
      <p>Cache: {report.cache?.ready ? 'cobertura verificada por contenido' : 'no disponible'}.
        Proveedor: {report.provider?.configured ? 'clave configurada (sin comprobar servicio)' : 'falta clave'}.
        Modelo: {report.provider?.model_available ? report.provider.model : 'no disponible en catálogo'}.</p>
      {report.cache?.missing_dates?.length > 0 && <p>Fechas sin cache: {report.cache.missing_dates.join(', ')}</p>}
      {report.cache?.message && <p>{report.cache.message}</p>}
      {report.launch?.coordinator_message && <p role="alert">{report.launch.coordinator_message}</p>}
      {Array.isArray(report.launch?.config_errors) && report.launch.config_errors.map((error: string, index: number) =>
        <p key={index} role="alert">{error}</p>)}
      {(['oi', 'liquidations'] as const).map((family) => {
        const summary = report.excluded_families?.[family]
        if (!summary?.missing_count) return null
        const ranges = (summary.ranges as string[][]).map(([first, last]) => first === last ? first : `${first}–${last}`).join(', ')
        return <p key={family} style={{ color: '#f59e0b' }}>
          {family === 'oi' ? 'OI' : 'Liquidaciones'} sin datos en {summary.missing_count} {summary.missing_count === 1 ? 'día' : 'días'} de la ventana ({summary.first_missing}–{summary.last_missing}): {ranges}{summary.ranges_truncated ? ', …' : ''}; esos indicadores no se ofrecen.
        </p>
      })}
      {report.effective_fitness_targets && typeof report.effective_fitness_targets === 'object'
        && <EffectiveFitnessTargets targets={report.effective_fitness_targets} prefilterMinPf={report.prefilter_min_pf} />}
      <p>Presupuesto configurado: ${money(report.cost?.max_budget_usd ?? 0)}.</p>
      {typeof report.cost?.upper_bound_usd === 'number' ? <>
        {typeof report.cost.realistic_estimate_usd === 'number'
          ? <p>Estimación realista del costo: ${money(report.cost.realistic_estimate_usd)}.</p>
          : <p>Estimación realista no disponible.</p>}
        <p>Peor caso teórico: ${money(report.cost.worst_case_usd ?? report.cost.upper_bound_usd)}. <HelpPopover label="Ayuda: Peor caso teórico"><p>En el peor caso teórico ${money(report.cost.worst_case_usd ?? report.cost.upper_bound_usd)}; la reserva en ejecución corta antes de pasar el tope.</p></HelpPopover></p>
        {report.cost.breakdown && <dl aria-label="Desglose del costo estimado">
          {Object.entries(report.cost.breakdown as Record<string, number>).map(([key, value]) => <div key={key}>
            <dt>{({ designer: 'Diseñador', planner: 'Planner', repair: 'Reparación', critic: 'Crítico', fallback_switch: 'Cambio de proveedor' } as Record<string, string>)[key] ?? key}</dt>
            <dd>${money(value)}</dd>
          </div>)}
        </dl>}
        {report.cost.cap_below_bound && <p style={{ color: '#fbbf24' }}>{report.cost.message}</p>}
        {report.cost.tier_pricing_known === false && <p>Tarifa superior no documentada; se usa tarifa base. <HelpPopover label="Ayuda: Tarifa superior"><p>La tarifa superior no está documentada para algún modelo; se usa su tarifa base.</p></HelpPopover></p>}
        <p>No garantiza límite de gasto; excluye cargos y cambios de precio. <HelpPopover label="Ayuda: Límites de precios"><p>No cubre cargos que el proveedor no informa ni cambios de precio posteriores a la fecha del catálogo. No garantiza un límite de gasto.</p></HelpPopover></p>
      </> : <p>Salida planificada (una respuesta por iteración): {typeof report.cost?.output_only_upper_usd === 'number'
        ? `$${money(report.cost.output_only_upper_usd)}` : 'sin estimación'}.
        No es costo total: excluye entrada variable, reintentos y cambios de tarifa. Tampoco garantiza un límite de gasto.</p>}
    </div>}
  </section>
}
