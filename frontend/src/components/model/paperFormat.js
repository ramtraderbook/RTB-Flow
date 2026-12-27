import { formatNumber, formatSigned } from '../../utils/format'
import { formatUtcDateTime, isNum, parseUtcMs } from './modelFormat'

export const PAPER_ACCOUNTS = [{ id: 'A' }, { id: 'B' }]
export const START_COMMAND = 'scripts\\start_model_paper.cmd'
const SUPERVISOR = '.venv-nautilus\\Scripts\\python.exe scripts\\model_paper_supervisor.py'
const EPS = 1e-9

export const dash = (value, format) => (isNum(value) ? format(value) : '—')
export const usdt = (v) => dash(v, (n) => `${formatNumber(n, 2)} USDT`)
export const signedUsdt = (v) => dash(v, (n) => `${formatSigned(n, 2)} USDT`)
export const pct = (v) => dash(v, (n) => `${formatNumber(n, 2)} %`)
export const signedPct = (v) => dash(v, (n) => `${formatSigned(n, 2)} %`)
export const btc = (v) => dash(v, (n) => `${formatNumber(n, 3)} BTC`)
export const price = (v) => (isNum(v) && v > 0 ? formatNumber(v, 1) : '—')
export const when = (v) => (v === null || v === undefined ? '—' : formatUtcDateTime(v))

// Every code the model bot and the paper API can report.
const REASONS = {
  missing_score: 'no hay puntaje del modelo',
  score_too_large: 'el archivo de puntaje es demasiado grande',
  unreadable_score: 'no se pudo leer el puntaje del modelo',
  invalid_json: 'el archivo de puntaje está dañado',
  missing_decision_ts: 'la decisión no trae su hora',
  missing_generated_at: 'la decisión no dice cuándo se publicó',
  future_decision: 'la decisión tiene fecha futura',
  status_not_applied: 'el modelo no llegó a aplicar la decisión',
  invalid_target: 'la exposición pedida no es válida',
  history_missing: 'la decisión no está en el historial del modelo',
  recalculated_record: 'la decisión fue recalculada después, no publicada en vivo',
  history_inconsistent: 'el puntaje y el historial del modelo no coinciden',
  stale_publication: 'la decisión se publicó demasiado tarde',
  published_while_off: 'se publicó con el bot apagado',
  not_seen: 'el bot no llegó a verla',
  no_new_decision: 'no llegó una decisión nueva a tiempo',
  unusable: 'la decisión no se pudo usar',
  not_available: 'no hay decisión disponible',
  status_paused: 'la cuenta estaba pausada',
  status_ended: 'la prueba de la cuenta había terminado',
  status_stopped: 'la cuenta estaba apagada',
  status_restoring: 'la cuenta se estaba recuperando',
  no_recent_trade: 'no llegan operaciones del mercado',
  min_notional: 'el cambio no llega al mínimo de Binance',
  zero_delta: 'no había nada que cambiar',
  data_safety: 'los datos no eran confiables',
  no_price: 'no había precio',
  merged_into_next_target: 'se unió con el objetivo siguiente',
  decision_stale: 'la decisión quedó vieja',
  decision_unavailable: 'no había decisión disponible',
  stop: 'se apagó el bot',
  change: 'cambio de posición',
  manual_pause: 'se pausó a mano',
  manual_flatten: 'cierre pedido a mano',
  day_loss_pause: 'la pérdida del día llegó al límite; se canceló la orden y se cerró la posición',
  drawdown_warn: 'la caída desde el máximo llegó al aviso',
  drawdown_pause: 'la caída desde el máximo llegó al límite de pausa; se canceló la orden y se cerró la posición',
  drawdown_end: 'la caída llegó al límite final de la prueba',
  position_mismatch: 'la posición del motor no coincide con la esperada; la posición se conserva',
  heartbeat_stale: 'no hay señal de vida reciente',
  state_file_absent: 'no hay archivo de estado',
  state_file_unreadable: 'no se pudo leer el archivo de estado',
  state_file_too_large: 'el archivo de estado es demasiado grande',
  state_file_corrupt: 'el archivo de estado está dañado',
  records_too_large: 'los registros son demasiado grandes',
  records_unreadable: 'no se pudieron leer los registros',
  records_do_not_match_position: 'los registros no coinciden con la posición',
  price_unknown: 'falta un precio en los registros',
  no_consumed_decision: 'la cuenta todavía no usó ninguna decisión',
  no_points_in_window: 'no hay datos en el período',
  equity_file_absent: 'todavía no hay historial de equity',
  equity_file_unreadable: 'no se pudo leer el historial de equity',
  history_unavailable: 'no se pudo leer el historial del modelo',
  log_write_failed: 'no se pudieron guardar los registros',
  rounds_to_zero: 'el tamaño redondea a cero',
  clock_difference: 'la hora de los precios no coincide con el reloj del equipo',
  status_closing: 'la cuenta estaba cerrando la posición',
  status_held_no_data: 'la cuenta mantenía la posición porque faltaban datos',
  older_decision: 'llegó una decisión más vieja que la que está en uso',
  target_changed: 'el modelo cambió el objetivo de una decisión ya usada',
  new_decision_waiting: 'hay una decisión nueva que todavía no se puede tomar',
  waiting_first_decision: 'esperando la primera decisión; MAREA decide cada 4 horas y se publica unos 12 minutos después',
  market_data_stale: 'los precios de mercado se cortaron',
  restart: 'el bot se reinició',
  waiting_for_data: 'esperando que vuelvan los precios para cerrar',
  no_fill_for_72h: 'no cumple: 72 horas sin ninguna orden completada',
  difference_unavailable: 'todavía no se puede calcular la diferencia con el modelo',
  difference_judged_on_account_A: 'la diferencia con el modelo se juzga solo en la cuenta A',
  config_mismatch: 'el capital o el apalancamiento guardados no coinciden con la configuración; no opera',
}

export function accountLabel(id, account) {
  const { initial_capital: capital, leverage } = account || {}
  if (!isNum(capital) || !isNum(leverage)) return `Cuenta ${id}`
  return `${formatNumber(capital, 0)} USDT ${leverage === 1 ? 'sin apalancar' : `por ${formatNumber(leverage, 0)}`}`
}

const plural = (n, one, many) => `${n} ${Number(n) === 1 ? one : many}`

// S10 reasons carry their numbers after a colon.
const COUNTED_REASONS = {
  decisions_not_matching: (v) => `${plural(v, 'decisión no coincide', 'decisiones no coinciden')} con el modelo`,
  decisions: (have, need) => `hay ${have} de ${need} decisiones necesarias`,
  hours_with_position: (have, need) => `hay ${have} de ${need} horas necesarias con posición`,
  orders_filled: (filled, ended) => `solo ${filled} de ${ended} órdenes completadas (hace falta el 95 %)`,
  filled_orders: (have, need) => `hay ${have} de ${need} órdenes completadas necesarias`,
  decisions_source_late: (v) => `${plural(v, 'decisión publicada', 'decisiones publicadas')} tarde por el modelo (${Number(v) === 1 ? 'no cuenta' : 'no cuentan'} contra el bot)`,
  fill_rate_below_half: (filled, ended) => `no cumple: solo ${filled} de ${ended} órdenes completadas, menos de la mitad`,
  difference_pct: (v) => `la diferencia con el modelo es ${formatSigned(Number(v), 3)} % del capital (máximo 0,5 %)`,
}

export function reasonText(code) {
  if (!code) return 'motivo no informado'
  const [name, value] = String(code).split(':')
  if (value !== undefined && Object.hasOwn(COUNTED_REASONS, name)) return COUNTED_REASONS[name](...value.split('/'))
  return REASONS[code] || `motivo sin traducir (${code})`
}

export const sentence = (code) => {
  const text = reasonText(code)
  return `${text.charAt(0).toUpperCase()}${text.slice(1)}.`
}

export function accountState(account, id) {
  const a = account || {}
  const make = (label, tone, reason, action) => ({ label, tone, reason, action })
  const resume = `Para reanudar: ${SUPERVISOR} resume --account ${id}`
  const start = `Encender con ${START_COMMAND}`
  if (a.status === 'running') return make('funcionando', 'ok', 'Funciona con normalidad.', 'Nada que hacer.')
  if (a.status === 'closing') {
    const order = a.open_order?.order_type === 'MARKET' ? a.open_order.reason : null
    const why = sentence(a.closing?.reason || order || a.end_reason || a.pause_reason)
    const waiting = a.closing?.waiting
    return make('cerrando la posición', 'warn', waiting ? `${why} ${sentence(waiting)}` : why,
      waiting === 'waiting_for_data' ? 'Nada que hacer: cierra cuando vuelvan los precios.' : 'Esperar a que termine de cerrar.')
  }
  if (a.status === 'paused') {
    const reason = sentence(a.pause_reason)
    const silent = a.stale ? ` El proceso no da señal de vida: antes hay que encenderlo (${START_COMMAND}).` : ''
    if (a.pause_reason === 'log_write_failed') {
      return make('pausada', 'warn', reason, `Nada que hacer: se reanuda sola cuando vuelve a poder guardarlos.${silent}`)
    }
    if (a.pause_reason === 'config_mismatch') {
      return make('pausada', 'warn', reason,
        `Para empezar la cuenta de nuevo (lo anterior se archiva): ${SUPERVISOR} reset-account --account ${id} --confirm`)
    }
    const review = a.pause_reason === 'position_mismatch'
      ? `Revisar la posición antes de reanudar. ${resume}`
      : `Revisar el motivo. ${resume}`
    return make('pausada', 'warn', reason, `${review}${silent}`)
  }
  if (a.status === 'ended') {
    return make('terminada', 'bad', sentence(a.end_reason || 'drawdown_end'), 'La prueba terminó y no se reanuda.')
  }
  if (a.status === 'stopped') {
    return make('apagada', 'off', 'Se apagó con el script de parada; la posición simulada se conserva.', start)
  }
  if (a.status === 'stale') {
    return make('sin señal de vida', 'bad', 'No hay señal de vida hace más de 90 segundos.',
      `Ver ${SUPERVISOR} status. ${start}`)
  }
  if (a.status === 'not_available') {
    return make('apagada', 'off', 'Nunca se encendió: no hay archivo de estado.', start)
  }
  if (a.status === 'restoring') {
    return make('recuperando', 'warn', 'Recuperando la posición tras un reinicio.', 'Esperar unos segundos.')
  }
  if (a.status === 'error') {
    return make('sin lectura', 'bad', sentence(a.reason),
      'Avisar para revisar el archivo de estado.')
  }
  return make('sin lectura', 'bad', `Estado no reconocido: ${a.status || 'no informado'}.`, 'Avisar para revisarlo.')
}

export function dataSafetyNotes(account) {
  const safety = account?.data_safety
  if (!safety) return []
  const note = (what, code) => {
    const known = !reasonText(code).startsWith('motivo ')
    return `${what} (${reasonText(code)}): no abre ni aumenta posición; reducir sí puede.${known ? ' Nada que hacer.' : ''}`
  }
  const notes = []
  if (safety.decision_reason === 'waiting_first_decision') {
    notes.push(`${sentence(safety.decision_reason)} Nada que hacer.`)
  } else if (safety.decision_status && !['ok', 'not_checked'].includes(safety.decision_status)) {
    notes.push(note('Sin decisión utilizable del modelo', safety.decision_reason))
  }
  if (safety.market_data_status && safety.market_data_status !== 'fresh') {
    // Before the first trade there is no market reason yet.
    notes.push(note('Sin precio de mercado reciente', safety.market_data_reason || 'no_recent_trade'))
  }
  return notes
}

export function neverStarted(status) {
  const accounts = Object.values(status?.accounts || {})
  return accounts.length > 0 && accounts.every((a) => a.status === 'not_available')
}

export function runningState(entry) {
  if (!entry?.data || entry.stale) return 'sin lectura'
  return Object.values(entry.data.accounts || {}).some((a) => ['running', 'closing'].includes(a.status)) ? 'activo' : 'apagado'
}

export function limitTone(used) {
  if (used >= 0.9 - EPS) return 'negative'
  return used >= 0.7 - EPS ? 'warning' : 'neutral'
}

/** Three or four round values that cover min..max. */
export function percentTicks(min, max) {
  if (!(max > min)) return [min - 1, min, min + 1]
  for (let magnitude = 10 ** Math.floor(Math.log10((max - min) / 3)); ; magnitude *= 10) {
    for (const factor of [1, 2, 2.5, 5]) {
      const step = factor * magnitude
      const first = Math.floor(min / step + EPS)
      const count = Math.ceil(max / step - EPS) - first + 1
      if (count <= 4) {
        return Array.from({ length: Math.max(3, count) }, (_, i) => Number(((first + i) * step).toFixed(10)))
      }
    }
  }
}

export function limitRows(account) {
  const limits = account?.limits || {}
  const row = (id, label, current, limit) => {
    const value = isNum(current) ? current : null
    const max = isNum(limit) ? limit : null
    const known = value !== null && max !== null
    return {
      id, label, current: value, limit: max,
      left: known ? Math.max(0, Math.round((max - value) * 1e6) / 1e6) : null,
      used: known && max > 0 ? Math.min(1, Math.max(0, value / max)) : null,
      reached: known && value >= max - EPS,
    }
  }
  return [
    row('warn', 'Aviso', account?.drawdown_pct, limits.warn_drawdown_pct),
    row('pause', 'Pausa', account?.drawdown_pct, limits.pause_drawdown_pct),
    row('end', 'Fin', account?.drawdown_pct, limits.end_drawdown_pct),
    row('day', 'Pausa del día', account?.day_loss_pct, limits.pause_day_loss_pct),
  ]
}

const VERDICT_STATES = { pass: 'pass', fail: 'fail' }
const okState = (ok) => (ok === true ? 'pass' : ok === false ? 'fail' : 'unknown')

/** The server's S10 judgement; the page adds no rule of its own. */
export function s10Checks(account, id) {
  const s10 = account?.s10 || {}
  const reasons = Array.isArray(s10.reasons) ? s10.reasons : []
  const why = (...names) => reasons.filter((r) => names.includes(r.split(':')[0])).map(reasonText).join('; ')
  const diff = account?.s10_difference_pct
  const computed = isNum(diff)
    ? `${formatSigned(diff, 2)} % del capital · calculado ${when(account.s10_computed_at_ms)}` : ''
  const general = reasons.filter((r) => !['difference_judged_on_account_A', 'decisions_source_late'].includes(r.split(':')[0])).map(reasonText).join('; ')
  return [
    { id: 'verdict', label: 'Resultado', state: VERDICT_STATES[s10.verdict] || 'unknown', detail: general },
    {
      id: 'decisions', label: 'Decisiones iguales al modelo', state: okState(s10.decisions_ok),
      detail: why('decisions_not_matching', 'decisions'),
    },
    {
      id: 'filled', label: 'Órdenes completadas (al menos 95 %)', state: okState(s10.fills_ok),
      detail: why('orders_filled', 'filled_orders', 'fill_rate_below_half', 'no_fill_for_72h'),
    },
    {
      id: 'diff',
      label: 'Diferencia con el modelo (máximo 0,5 % del capital)',
      state: id === 'A' ? okState(s10.difference_ok) : 'info',
      detail: id === 'A' ? computed
        : `En esta cuenta se juzgan solo decisiones y órdenes completadas.${computed && ` ${computed}`}`,
    },
  ]
}

const SIZE_SKIPS = { min_notional: 'changes_skipped_minimum', rounds_to_zero: 'changes_skipped_rounding' }

/** The last change, if it was skipped for its size and the model still asks for it. */
export function lastSkip(orders, account) {
  const last = (Array.isArray(orders) ? orders : []).filter((o) => o.event === 'skip' || o.event === 'intent').pop()
  if (last?.event !== 'skip' || !Object.hasOwn(SIZE_SKIPS, last.reason)) return null
  if (!(Math.abs(last.target_exposure - account?.target_exposure) <= 1e-12)) return null
  return { reason: last.reason, target: last.target_exposure, count: account.counters?.[SIZE_SKIPS[last.reason]] }
}

export function modelFlagNotes(flags) {
  const count = (name) => (Array.isArray(flags) ? flags : []).filter((f) => f.startsWith(`${name}:`)).length
  const approximated = count('price_approximated')
  const pending = count('price_pending')
  const notes = []
  if (approximated) {
    notes.push(`Precio aproximado en ${plural(approximated, 'decisión', 'decisiones')} de la línea del modelo.`)
  }
  if (pending) {
    notes.push(`${plural(pending, 'decisión', 'decisiones')} sin precio todavía: no ${pending === 1 ? 'entra' : 'entran'} en la línea del modelo.`)
  }
  return notes
}

/** Paper equity and the API's model line, both as % over initial capital on their shared dates. */
export function buildComparison(equity, capital) {
  const series = (rows, key) => (Array.isArray(rows) ? rows : [])
    .map((p) => ({ ms: parseUtcMs(p?.ts), value: p?.[key] }))
    .filter((p) => p.ms !== null && isNum(p.value))
    .sort((a, b) => a.ms - b.ms)
  const paper = series(equity?.points, 'equity')
  if (paper.length < 2) return { reason: 'Todavía no hay historial de equity suficiente para dibujar la curva.' }
  if (!isNum(capital) || capital <= 0) return { reason: 'No se conoce el capital inicial de la cuenta.' }
  if (!Array.isArray(equity.model_points)) return { reason: 'El servicio todavía no informa la línea del modelo.' }
  if (equity.model_status !== 'ok') {
    return { reason: `No se puede dibujar la línea del modelo: ${reasonText(equity.model_status)}.` }
  }
  const model = series(equity.model_points, 'result_pct')
  const from = Math.max(paper[0].ms, model[0]?.ms ?? Infinity)
  const shared = {
    paper: paper.filter((p) => p.ms >= from).map((p) => ({ ms: p.ms, pct: (p.value / capital - 1) * 100 })),
    model: model.filter((p) => p.ms >= from).map((p) => ({ ms: p.ms, pct: p.value })),
  }
  if (shared.paper.length < 2 || shared.model.length < 2) {
    return { reason: 'Todavía no hay fechas compartidas suficientes para comparar.' }
  }
  const to = Math.max(shared.paper[shared.paper.length - 1].ms, shared.model[shared.model.length - 1].ms)
  return { reason: null, from, to, ...shared }
}
