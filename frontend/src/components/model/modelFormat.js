import { formatNumber, formatSigned } from '../../utils/format'

export const HOUR_MS = 3_600_000
export const DAY_MS = 86_400_000

export const SCORE_LABEL_COLORS = {
  'compra fuerte': '#22c55e',
  'venta fuerte': '#ef4444',
  neutral: '#94a3b8',
}

export const CONTRIBUTION_NAMES = {
  order_flow: 'flujo',
  order_book: 'DOM',
  positioning: 'posicionamiento',
  price_volatility: 'precio',
  levels: 'niveles',
}

export const REASON_LABELS = {
  last_hour_lacks_trades: 'la última hora no tiene trades',
  last_hour_lacks_klines: 'la última hora no tiene precios',
  more_than_10pct_of_168h_lack_trades_or_depth: 'más del 10 % de las últimas 168 h sin trades o DOM',
  latest_hour_stale: 'lectura desactualizada (más de 2 h 30 min)',
  history_file_absent: 'sin archivo de historial',
  history_file_empty: 'historial vacío',
  history_file_unreadable: 'no se pudo leer el historial',
  no_valid_records: 'sin registros válidos',
  model_not_available_for_month: 'modelo no disponible para este mes',
  no_current_price: 'sin precio actual',
  no_price_available: 'sin precio disponible',
  no_price_after_pending_close: 'sin precio después del cierre pendiente',
  positions_file_absent: 'sin archivo de posiciones',
  positions_file_empty: 'sin posiciones',
  positions_file_unreadable: 'no se pudo leer el archivo de posiciones',
  results_file_absent: 'sin resultados de backtesting',
  results_file_corrupt: 'resultados de backtesting corruptos',
  results_file_too_large: 'resultados de backtesting demasiado grandes',
  results_file_unreadable: 'no se pudo leer los resultados',
  read_error: 'no se pudo leer la respuesta',
  invalid_hours: 'ventana de horas inválida',
}

export function isNum(value) {
  return typeof value === 'number' && Number.isFinite(value)
}

function num(value) {
  return isNum(value) ? value : null
}

function text(value) {
  return typeof value === 'string' ? value : null
}

function bool(value) {
  return value === true
}

export function parseUtcMs(value) {
  if (isNum(value)) return value
  if (typeof value !== 'string' || !value.trim()) return null
  let raw = value.trim()
  if (/^\d{4}-\d{2}-\d{2}$/.test(raw)) raw = `${raw}T00:00:00Z`
  else if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2}(\.\d+)?)?$/.test(raw)) {
    raw = raw.replace(' ', 'T') + 'Z'
  } else if (raw.endsWith('z')) raw = raw.slice(0, -1) + 'Z'
  const ms = Date.parse(raw)
  return Number.isFinite(ms) ? ms : null
}

function pad2(n) {
  return String(n).padStart(2, '0')
}

export function formatUtcDateTime(value, { withYear = false } = {}) {
  const ms = parseUtcMs(value)
  if (ms === null) return '—'
  const d = new Date(ms)
  const dd = pad2(d.getUTCDate())
  const mm = pad2(d.getUTCMonth() + 1)
  const hh = pad2(d.getUTCHours())
  const mi = pad2(d.getUTCMinutes())
  return withYear ? `${dd}/${mm}/${d.getUTCFullYear()} ${hh}:${mi} UTC` : `${dd}/${mm} ${hh}:${mi} UTC`
}

export function formatUtcDateTimeNoUtc(value, { withYear = true } = {}) {
  const ms = parseUtcMs(value)
  if (ms === null) return '—'
  const d = new Date(ms)
  const dd = pad2(d.getUTCDate())
  const mm = pad2(d.getUTCMonth() + 1)
  const hh = pad2(d.getUTCHours())
  const mi = pad2(d.getUTCMinutes())
  return withYear ? `${dd}/${mm}/${d.getUTCFullYear()} ${hh}:${mi}` : `${dd}/${mm} ${hh}:${mi}`
}

export function formatUtcDate(value) {
  const ms = parseUtcMs(value)
  if (ms === null) return '—'
  const d = new Date(ms)
  return `${pad2(d.getUTCDate())}/${pad2(d.getUTCMonth() + 1)}/${d.getUTCFullYear()}`
}

export function formatUtcDayMonth(value) {
  const ms = parseUtcMs(value)
  if (ms === null) return '—'
  const d = new Date(ms)
  return `${pad2(d.getUTCDate())}/${pad2(d.getUTCMonth() + 1)}`
}

export function fmtHourUtc(ts) {
  if (!isNum(ts)) return '—'
  return formatUtcDateTime(ts)
}

export function formatUtcHhMm(value) {
  const ms = parseUtcMs(value)
  if (ms === null) return null
  const d = new Date(ms)
  return `${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}`
}

export function formatScoreValue(value) {
  return isNum(value) ? formatNumber(value, 1) : '—'
}

export function formatPriceValue(value, decimals = 1) {
  return isNum(value) ? formatNumber(value, decimals) : '—'
}

export function formatForecastPct(value) {
  if (!isNum(value)) return '—'
  const prefix = value >= 0 ? '+' : ''
  return `${prefix}${formatNumber(value, 2)} %`
}

export function formatSignedPct(value, decimals = 2) {
  if (!isNum(value)) return '—'
  return `${formatSigned(value, decimals)} %`
}

export function formatPlainPct(value, decimals = 2) {
  return isNum(value) ? `${formatNumber(value, decimals)} %` : '—'
}

export function periodCostNote(period) {
  const costs = period?.costs
  if (!costs || !isNum(costs.fee_pct_per_side)) return null
  const fee = costs.fee_pct_per_side
  const decimals = Math.abs(fee) < 0.1 ? 3 : 2
  // Spot has no funding, whatever the export declares.
  const funding = period.market === 'spot' ? ', sin funding (spot)'
    : costs.funding_included === false ? '' : ' y funding incluidos'
  return `comisión ${formatNumber(fee, decimals)} % por lado${funding}`
}

export function formatBtcDelta(value, decimals = 1) {
  if (!isNum(value)) return '—'
  return `${formatSigned(value, decimals)} BTC`
}

export function formatSide(side) {
  const s = typeof side === 'string' ? side.trim().toLowerCase() : ''
  if (s === 'long' || s === 'largo') return 'Largo'
  if (s === 'short' || s === 'corto') return 'Corto'
  return '—'
}

export function normalizeSide(side) {
  const s = typeof side === 'string' ? side.trim().toLowerCase() : ''
  if (s === 'long' || s === 'largo') return 'long'
  if (s === 'short' || s === 'corto') return 'short'
  return null
}

export const EXIT_THRESHOLDS = [40, 50, 60]

export function sideFromExposure(exposure) {
  if (!isNum(exposure)) return null
  const pct = exposure * 100
  if (Math.abs(pct) < 0.5) return null
  return pct > 0 ? 'long' : 'short'
}

// Same strict boundaries as ms_core -> v4avg.ps: a long rule with exit X leaves
// when score < X; a short rule with exit X leaves when score > 100 - X.
export function exitThresholdState(side, score) {
  const s = normalizeSide(side)
  const value = isNum(score) ? score : null
  const exits = []
  if (s === 'long' && value !== null) {
    for (const x of EXIT_THRESHOLDS) if (value < x) exits.push(x)
  } else if (s === 'short' && value !== null) {
    for (const x of EXIT_THRESHOLDS) if (value > 100 - x) exits.push(x)
  }
  return {
    side: s,
    exits,
    stay: s && value !== null ? exits.length === 0 : null,
    entryLong: value !== null ? value >= 80 : false,
    entryShort: value !== null ? value <= 20 : false,
  }
}

export function exitLegendRows(side) {
  const s = normalizeSide(side)
  if (s === 'long') {
    return [
      { label: 'Puntaje < 40', exits: [40, 50, 60], entry: null, text: 'salen todas las reglas largas (salidas 40, 50 y 60)' },
      { label: '40 ≤ puntaje < 50', exits: [50, 60], entry: null, text: 'salen las reglas con salida 60 y 50' },
      { label: '50 ≤ puntaje < 60', exits: [60], entry: null, text: 'salen las reglas con salida 60' },
      { label: 'Puntaje ≥ 60', exits: [], entry: null, text: 'siguen todas las reglas largas' },
      { label: 'Puntaje ≤ 20', exits: [], entry: 'short', text: 'pueden entrar reglas cortas (umbral 20/15/10/5)' },
    ]
  }
  if (s === 'short') {
    return [
      { label: 'Puntaje > 60', exits: [40, 50, 60], entry: null, text: 'salen todas las reglas cortas (salidas 40, 50 y 60)' },
      { label: '50 < puntaje ≤ 60', exits: [50, 60], entry: null, text: 'salen las reglas con salida 60 y 50' },
      { label: '40 < puntaje ≤ 50', exits: [60], entry: null, text: 'salen las reglas con salida 60' },
      { label: 'Puntaje ≤ 40', exits: [], entry: null, text: 'siguen todas las reglas cortas' },
      { label: 'Puntaje ≥ 80', exits: [], entry: 'long', text: 'pueden entrar reglas largas (umbral 80/85/90/95)' },
    ]
  }
  return [
    { label: 'Puntaje ≤ 20', exits: [], entry: 'short', text: 'pueden entrar reglas cortas (umbral 20/15/10/5)' },
    { label: 'Puntaje ≥ 80', exits: [], entry: 'long', text: 'pueden entrar reglas largas (umbral 80/85/90/95)' },
  ]
}

export function exitOutcomeText(side, score) {
  const s = normalizeSide(side)
  if (!isNum(score)) return 'Sin puntaje actual: no se puede ubicar la escala.'
  if (!s) {
    const entries = []
    if (score <= 20) entries.push('pueden entrar reglas cortas (≤ 20)')
    if (score >= 80) entries.push('pueden entrar reglas largas (≥ 80)')
    if (entries.length > 0) return `Sin posición: ${entries.join('; ')}.`
    return 'Sin posición: solo hay entradas cortas ≤ 20 o largas ≥ 80.'
  }
  const state = exitThresholdState(s, score)
  const sideWord = s === 'long' ? 'larga' : 'corta'
  if (state.exits.length === 0) {
    const bound = s === 'long' ? '≥ 60' : '≤ 40'
    return `Con este puntaje (${bound}) no sale ninguna regla ${sideWord}: siguen todas.`
  }
  const thresholds = state.exits.slice().sort((a, b) => b - a).join(', ')
  if (state.exits.length === EXIT_THRESHOLDS.length) {
    return `Con este puntaje salen todas las reglas ${sideWord}s (salidas ${thresholds}).`
  }
  return `Con este puntaje salen las reglas ${sideWord}s con salida ${thresholds}.`
}

export function gaugeSideText(side) {
  const s = normalizeSide(side)
  if (s === 'long') {
    return 'Posición larga: sale si el puntaje cae por debajo de 40/50/60 (la regla con salida X sale si el puntaje < X).'
  }
  if (s === 'short') {
    return 'Posición corta: sale si el puntaje supera 60/50/40 (100 − salida; la regla con salida X sale si el puntaje > 100 − X).'
  }
  return 'Sin posición: solo zonas de entrada (corta ≤ 20 · larga ≥ 80).'
}

export function niceTicks(min, max, count = 4) {
  if (!isNum(min) || !isNum(max) || !(max > min)) return []
  const span = max - min
  const raw = span / Math.max(1, count - 1)
  const mag = 10 ** Math.floor(Math.log10(raw))
  const norm = raw / mag
  let step = norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 2.5 ? 2.5 : norm <= 5 ? 5 : 10
  step *= mag
  const start = Math.ceil(min / step) * step
  const out = []
  for (let v = start; v <= max + step * 1e-9; v += step) {
    out.push(Number(v.toFixed(10)))
  }
  return out
}

export function sourceMix(hours) {
  const list = Array.isArray(hours) ? hours : []
  let recalculated = 0
  let live = 0
  for (const h of list) {
    if (!h) continue
    if (h.isRecalculated) recalculated += 1
    else live += 1
  }
  const total = list.length
  return {
    total,
    recalculated,
    live,
    mixed: recalculated > 0 && live > 0,
    allRecalculated: total > 0 && recalculated === total,
    allLive: total > 0 && live === total,
  }
}

export function decisionRows(hours) {
  const list = Array.isArray(hours) ? hours : []
  if (list.length === 0) return []
  const firstMs = parseUtcMs(list[0]?.hour_ts)
  const lastMs = parseUtcMs(list[list.length - 1]?.hour_ts)
  const groups = new Map()
  for (const h of list) {
    if (!h || !h.decision_ts) continue
    const decisionMs = parseUtcMs(h.decision_ts)
    if (firstMs !== null && decisionMs !== null && decisionMs < firstMs) continue
    if (lastMs !== null && decisionMs !== null && decisionMs > lastMs) continue
    if (!groups.has(h.decision_ts)) groups.set(h.decision_ts, [])
    groups.get(h.decision_ts).push(h)
  }
  const rows = []
  for (const [decisionTs, group] of groups) {
    group.sort((a, b) => (parseUtcMs(a.hour_ts) || 0) - (parseUtcMs(b.hour_ts) || 0))
    const selected = group[0]
    const execRecord = group.find((h) => isNum(h.execution_price))
    const price = execRecord ? execRecord.execution_price : selected.price_close
    rows.push({
      decision_ts: decisionTs,
      hour_ts: selected.hour_ts,
      execution_ts: selected.execution_ts,
      decision_score_percentile: isNum(selected.decision_score_percentile)
        ? selected.decision_score_percentile
        : selected.score_percentile,
      price: isNum(price) ? price : null,
      priceSource: execRecord ? 'execution' : 'hour',
      target_exposure: selected.target_exposure,
      previous_exposure: selected.previous_exposure,
      rules: selected.rules,
      isRecalculated: selected.isRecalculated,
    })
  }
  rows.sort((a, b) => (parseUtcMs(b.decision_ts) || 0) - (parseUtcMs(a.decision_ts) || 0))
  return rows
}

export const DECISION_STATUS_LABELS = {
  applied: 'aplicada',
  held_no_data: 'retenida sin datos',
}

export function decisionStatusLabel(status) {
  if (typeof status !== 'string' || !status.trim()) return '—'
  const key = status.trim().toLowerCase()
  return DECISION_STATUS_LABELS[key] || status
}

export function formatRuleCounts(rules) {
  if (!rules || typeof rules !== 'object') return '—'
  const part = (value, singular, plural) => {
    if (!isNum(value)) return '—'
    return `${formatNumber(value, 0)} ${Math.abs(value) === 1 ? singular : plural}`
  }
  return `${part(rules.long, 'larga', 'largas')} · ${part(rules.short, 'corta', 'cortas')} · ${part(rules.flat, 'plana', 'planas')}`
}

export function dayTicksWithoutCollision({ dayTicks, x, nowX, nowLabel, labelFor }) {
  const CHAR_W = 6.6
  const PAD = 6
  const nowWidth = String(nowLabel || '').length * CHAR_W
  const nowLeft = nowX - nowWidth - PAD
  const ticks = Array.isArray(dayTicks) ? dayTicks : []
  return ticks.filter((i) => {
    const label = String(labelFor(i) || '')
    const width = label.length * CHAR_W
    const cx = x(i)
    const left = cx - width / 2 - PAD
    const right = cx + width / 2 + PAD
    return right <= nowLeft || left >= nowX + PAD
  })
}

export function formatExposure(exposure) {
  if (!isNum(exposure)) return null
  const pct = exposure * 100
  if (Math.abs(pct) < 0.5) return 'Sin posición'
  const side = pct > 0 ? 'Largo' : 'Corto'
  return `${side} ${formatNumber(Math.round(Math.abs(pct)), 0)} %`
}

export function formatExposurePct(exposure, decimals = 1) {
  if (!isNum(exposure)) return '—'
  const pct = exposure * 100
  if (Math.abs(pct) < 0.5) return 'Sin posición'
  const side = pct > 0 ? 'Largo' : 'Corto'
  return `${side} ${formatNumber(Math.abs(pct), decimals)} %`
}

export function scoreLabelColor(label) {
  const key = typeof label === 'string' ? label.trim().toLowerCase() : ''
  return SCORE_LABEL_COLORS[key] || SCORE_LABEL_COLORS.neutral
}

export function topContributions(contributions, limit = 2) {
  if (!contributions || typeof contributions !== 'object') return '—'
  const items = Object.entries(contributions)
    .filter(([, value]) => isNum(value) && value !== 0)
    .sort((a, b) => Math.abs(b[1]) - Math.abs(a[1]))
    .slice(0, limit)
  if (items.length === 0) return '—'
  return items
    .map(([key, value]) => {
      const name = CONTRIBUTION_NAMES[key] || key
      const arrow = value > 0 ? '▲' : '▼'
      return `${arrow} ${name}`
    })
    .join(' · ')
}

export function reasonLabel(code) {
  if (typeof code !== 'string') return ''
  return REASON_LABELS[code] || code
}

export function scoreReason(statusOrScore, maybeScore) {
  const status = typeof statusOrScore === 'string' ? statusOrScore : statusOrScore?.status
  const score = typeof statusOrScore === 'string' ? maybeScore : statusOrScore
  if (status === 'not_available') {
    const raw = score && score.data_quality ? score.data_quality.not_available_reasons : null
    const list = Array.isArray(raw) ? raw : Array.isArray(score?.reason) ? score.reason : []
    const reasons = list.filter((r) => typeof r === 'string' && r).map((r) => reasonLabel(r))
    return reasons.length > 0 ? reasons.join(' · ') : 'datos insuficientes'
  }
  if (status === 'stale') return 'lectura desactualizada (más de 2 h 30 min)'
  if (status === 'missing') return 'sin archivo de puntaje'
  if (status === 'error') return 'no se pudo leer el puntaje'
  if (status === 'not_available') return 'datos insuficientes'
  return 'datos insuficientes'
}

export function mapScorePayload(payload) {
  const p = payload && typeof payload === 'object' ? payload : {}
  const contributions = p.contributions_ridge && typeof p.contributions_ridge === 'object'
    ? Object.fromEntries(Object.entries(p.contributions_ridge).map(([k, v]) => [k, num(v)]))
    : null
  const rules = p.rules && typeof p.rules === 'object'
    ? Object.fromEntries(Object.entries(p.rules).map(([k, v]) => [k, num(v)]))
    : null
  const rawReasons = p.data_quality && Array.isArray(p.data_quality.not_available_reasons)
    ? p.data_quality.not_available_reasons
    : []
  return {
    status: text(p.status) || 'error',
    generated_at: text(p.generated_at),
    hour_ts: text(p.hour_ts),
    score_percentile: num(p.score_percentile),
    label: text(p.label),
    decision_ts: text(p.decision_ts),
    decision_score_percentile: num(p.decision_score_percentile),
    target_exposure: num(p.target_exposure),
    previous_exposure: num(p.previous_exposure),
    rules,
    next_decision_ts: text(p.next_decision_ts),
    contributions_ridge: contributions,
    data_quality: { not_available_reasons: rawReasons.filter((r) => typeof r === 'string') },
    approved_for_trading: false,
  }
}

export function mapHistoryRecord(record) {
  const r = record && typeof record === 'object' ? record : {}
  const rawForecasts = r.forecasts && typeof r.forecasts === 'object' ? r.forecasts : {}
  const rawContrib = r.contributions_ridge && typeof r.contributions_ridge === 'object'
    ? Object.fromEntries(Object.entries(r.contributions_ridge).map(([k, v]) => [k, num(v)]))
    : null
  const rawRules = r.rules && typeof r.rules === 'object'
    ? Object.fromEntries(Object.entries(r.rules).map(([k, v]) => [k, num(v)]))
    : null
  const rawInputs = r.inputs && typeof r.inputs === 'object' ? r.inputs : {}
  const inputs = {}
  for (const key of [
    'large_trade_delta_btc', 'small_trade_delta_btc', 'delta_ratio_24h',
    'dom_imbalance_1pct', 'dom_imbalance_2pct', 'open_interest', 'funding_bps',
    'top_trader_ratio', 'global_ratio', 'prior_day_vpoc', 'prior_day_vpoc_distance_pct',
  ]) {
    inputs[key] = num(rawInputs[key])
  }
  const reasons = Array.isArray(r.reason) ? r.reason.filter((x) => typeof x === 'string') : []
  const source = text(r.source)
  return {
    approved_for_trading: false,
    hour_ts: text(r.hour_ts),
    source,
    isRecalculated: source === 'recalculated',
    generated_at: text(r.generated_at),
    score_status: text(r.score_status) || 'not_available',
    reason: reasons,
    reasons,
    score_percentile: num(r.score_percentile),
    label: text(r.label),
    price_close: num(r.price_close),
    price_high: num(r.price_high),
    price_low: num(r.price_low),
    forecasts: {
      h8: num(rawForecasts['8h'] ?? rawForecasts.h8),
      h24: num(rawForecasts['24h'] ?? rawForecasts.h24),
      h72: num(rawForecasts['72h'] ?? rawForecasts.h72),
    },
    contributions_ridge: rawContrib,
    decision_ts: text(r.decision_ts),
    execution_ts: text(r.execution_ts),
    execution_price: num(r.execution_price),
    decision_score_percentile: num(r.decision_score_percentile),
    decision_status: text(r.decision_status),
    target_exposure: num(r.target_exposure),
    previous_exposure: num(r.previous_exposure),
    rules: rawRules,
    decision_model_month: text(r.decision_model_month),
    model_month: text(r.model_month),
    inputs,
  }
}

export function mapHistoryPayload(payload) {
  const p = payload && typeof payload === 'object' ? payload : {}
  const rawHours = Array.isArray(p.hours) ? p.hours : []
  const hours = rawHours
    .filter((h) => h && typeof h === 'object')
    .map(mapHistoryRecord)
    .sort((a, b) => (parseUtcMs(a.hour_ts) || 0) - (parseUtcMs(b.hour_ts) || 0))
  return {
    status: text(p.status) || 'error',
    approved_for_trading: false,
    warning: text(p.warning),
    hours_requested: num(p.hours_requested),
    latest_hour_ts: text(p.latest_hour_ts),
    hours,
    skipped_lines: isNum(p.skipped_lines) ? p.skipped_lines : 0,
    truncated: bool(p.truncated),
    reason: text(p.reason),
  }
}

export function mapAddition(item) {
  const a = item && typeof item === 'object' ? item : {}
  return {
    ts: text(a.ts),
    price: num(a.price),
    exposure_before: num(a.exposure_before),
    exposure_after: num(a.exposure_after),
    added: num(a.added),
    provisional: bool(a.provisional),
  }
}

export function mapTrade(item) {
  const t = item && typeof item === 'object' ? item : {}
  return {
    virtual: true,
    approved_for_trading: false,
    side: text(t.side),
    status: text(t.status),
    entry_ts: text(t.entry_ts),
    entry_price: num(t.entry_price),
    average_entry: num(t.average_entry),
    additions: Array.isArray(t.additions) ? t.additions.map(mapAddition) : [],
    exposure: num(t.exposure),
    close_ts: text(t.close_ts),
    close_price: num(t.close_price),
    gross_percent: num(t.gross_percent),
    costs_percent: num(t.costs_percent),
    funding_percent: num(t.funding_percent),
    unrealized_percent_of_capital: num(t.unrealized_percent_of_capital),
    result_percent_of_capital: num(t.result_percent_of_capital),
    entry_pre_window: bool(t.entry_pre_window),
    pending_execution_price: bool(t.pending_execution_price),
    entry_provisional: bool(t.entry_provisional),
    average_entry_provisional: bool(t.average_entry_provisional),
    funding_complete: t.funding_complete === false ? false : true,
    reason: text(t.reason),
  }
}

export function mapTradesPayload(payload) {
  const p = payload && typeof payload === 'object' ? payload : {}
  return {
    status: text(p.status) || 'error',
    approved_for_trading: false,
    virtual: true,
    warning: text(p.warning),
    current_price: num(p.current_price),
    current_price_hour_ts: text(p.current_price_hour_ts),
    latest_decision_ts: text(p.latest_decision_ts),
    open: Array.isArray(p.open) ? p.open.map(mapTrade) : [],
    closed: Array.isArray(p.closed) ? p.closed.map(mapTrade) : [],
    decisions: isNum(p.decisions) ? p.decisions : 0,
    skipped_lines: isNum(p.skipped_lines) ? p.skipped_lines : 0,
    truncated: bool(p.truncated),
    reason: text(p.reason),
  }
}

export function concentrationStats(trades, topN = 10) {
  const values = (Array.isArray(trades) ? trades : [])
    .map((t) => t?.pnl_pct)
    .filter((v) => isNum(v))
  if (values.length === 0) return null
  const sorted = values.slice().sort((a, b) => b - a)
  const topCount = Math.min(Math.max(1, topN), sorted.length)
  const topSum = sorted.slice(0, topCount).reduce((a, b) => a + b, 0)
  const positiveSum = values.filter((v) => v > 0).reduce((a, b) => a + b, 0)
  const total = values.reduce((a, b) => a + b, 0)
  return {
    count: values.length,
    topCount,
    topSum,
    total,
    rest: total - topSum,
    share: positiveSum > 0 ? (topSum / positiveSum) * 100 : null,
  }
}

function mapSeriesBlock(raw) {
  const block = raw && typeof raw === 'object' ? raw : {}
  return {
    source: text(block.source),
    generated_at: text(block.generated_at),
    methodology: text(block.methodology),
    series: Array.isArray(block.series) ? block.series : [],
  }
}

function mapPerPeriodBlock(raw) {
  const block = raw && typeof raw === 'object' ? raw : {}
  const rawTrades = block.trades && typeof block.trades === 'object' ? block.trades : null
  return {
    equity: mapSeriesBlock(block.equity),
    drawdown: mapSeriesBlock(block.drawdown),
    monthly: mapSeriesBlock(block.monthly),
    trades: rawTrades ? {
      source: text(rawTrades.source),
      generated_at: text(rawTrades.generated_at),
      methodology: text(rawTrades.methodology),
      note: text(rawTrades.note),
      total: num(rawTrades.total),
      items: Array.isArray(rawTrades.items) ? rawTrades.items : [],
    } : null,
  }
}

export function resolvePeriodView(backtesting, periodId) {
  const bt = backtesting && typeof backtesting === 'object' ? backtesting : {}
  const byPeriod = bt.seriesByPeriod && typeof bt.seriesByPeriod === 'object'
    ? bt.seriesByPeriod[periodId] || null
    : null
  const isDefault = periodId === 'dom_2024_2026'
  const pickSeries = (key, fallback) => {
    const own = byPeriod?.[key]?.series
    if (Array.isArray(own) && own.length > 0) return own
    if (isDefault && Array.isArray(fallback)) return fallback
    return []
  }
  const equity = pickSeries('equity', bt.equity)
  const drawdown = pickSeries('drawdown', bt.drawdown)
  const monthly = pickSeries('monthly', bt.monthly)
  let tradesBlock = byPeriod?.trades || null
  if (!tradesBlock && isDefault && Array.isArray(bt.trades)) {
    tradesBlock = {
      source: bt.tradesSource,
      generated_at: bt.tradesGeneratedAt,
      methodology: bt.tradesMethodology,
      note: bt.tradesNote,
      total: bt.tradesTotal,
      items: bt.trades,
    }
  }
  const tradeItems = tradesBlock && Array.isArray(tradesBlock.items) ? tradesBlock.items : []
  const tradesTotal = tradesBlock && isNum(tradesBlock.total) ? tradesBlock.total : tradeItems.length
  return {
    equity,
    drawdown,
    monthly,
    trades: tradeItems,
    tradesTotal,
    tradesBlock,
    equitySource: byPeriod?.equity?.source || (isDefault ? bt.equitySource : null),
    equityGeneratedAt: byPeriod?.equity?.generated_at || (isDefault ? bt.equityGeneratedAt : null),
    equityMethodology: byPeriod?.equity?.methodology || (isDefault ? bt.equityMethodology : null),
    monthlySource: byPeriod?.monthly?.source || (isDefault ? bt.monthlySource : null),
    monthlyGeneratedAt: byPeriod?.monthly?.generated_at || (isDefault ? bt.monthlyGeneratedAt : null),
    monthlyMethodology: byPeriod?.monthly?.methodology || (isDefault ? bt.monthlyMethodology : null),
    tradesSource: tradesBlock?.source || null,
    tradesGeneratedAt: tradesBlock?.generated_at || null,
    tradesMethodology: tradesBlock?.methodology || null,
    tradesNote: tradesBlock?.note || null,
  }
}

function mapPeriod(item) {
  const p = item && typeof item === 'object' ? item : {}
  const metrics = p.metrics && typeof p.metrics === 'object' ? p.metrics : {}
  return {
    id: text(p.id) || '',
    label: text(p.label) || text(p.id) || '',
    short_label: text(p.short_label),
    has_dom: bool(p.has_dom),
    market: text(p.market),
    years: Array.isArray(p.years) ? p.years : [],
    methodology: text(p.methodology),
    metrics,
    research_metrics: p.research_metrics && typeof p.research_metrics === 'object' ? p.research_metrics : null,
    window: p.window && typeof p.window === 'object' ? p.window : null,
    model: text(p.model),
    source: text(p.source),
    generated_at: text(p.generated_at),
    costs: p.costs && typeof p.costs === 'object' ? {
      fee_pct_per_side: num(p.costs.fee_pct_per_side),
      funding_included: p.costs.funding_included !== false,
      source: text(p.costs.source),
    } : null,
  }
}

export function mapResultsPayload(payload) {
  const p = payload && typeof payload === 'object' ? payload : {}
  const raw = p.backtesting && typeof p.backtesting === 'object' ? p.backtesting : null
  let backtesting = null
  if (raw) {
    const rawPeriods = raw.periods && typeof raw.periods === 'object'
      ? (Array.isArray(raw.periods.items) ? raw.periods.items : Array.isArray(raw.periods) ? raw.periods : [])
      : []
    const metricsBlock = raw.metrics && typeof raw.metrics === 'object' ? raw.metrics : {}
    const rawEquity = raw.equity && typeof raw.equity === 'object' ? raw.equity.series : Array.isArray(raw.equity) ? raw.equity : []
    const rawDrawdown = raw.drawdown && typeof raw.drawdown === 'object' ? raw.drawdown.series : Array.isArray(raw.drawdown) ? raw.drawdown : []
    const rawMonthly = raw.monthly && typeof raw.monthly === 'object' ? raw.monthly.series : Array.isArray(raw.monthly) ? raw.monthly : []
    const tradesBlock = raw.trades && typeof raw.trades === 'object' ? raw.trades : {}
    const tradeItems = Array.isArray(tradesBlock.items)
      ? tradesBlock.items
      : Array.isArray(tradesBlock) ? tradesBlock : Array.isArray(raw.trades) ? raw.trades : []
    backtesting = {
      source: text(raw.source),
      generated_at: text(raw.generated_at),
      main_source: text(raw.main_source),
      periods: rawPeriods.filter((x) => x && typeof x === 'object').map(mapPeriod),
      metrics: {
        data: metricsBlock.data && typeof metricsBlock.data === 'object' ? metricsBlock.data : {},
        source: text(metricsBlock.source),
        generated_at: text(metricsBlock.generated_at),
      },
      equity: Array.isArray(rawEquity) ? rawEquity : [],
      equitySource: text(raw.equity?.source),
      equityGeneratedAt: text(raw.equity?.generated_at),
      equityMethodology: text(raw.equity?.methodology),
      drawdown: Array.isArray(rawDrawdown) ? rawDrawdown : [],
      drawdownSource: text(raw.drawdown?.source),
      drawdownGeneratedAt: text(raw.drawdown?.generated_at),
      drawdownMethodology: text(raw.drawdown?.methodology),
      monthly: Array.isArray(rawMonthly) ? rawMonthly : [],
      monthlySource: text(raw.monthly?.source),
      monthlyGeneratedAt: text(raw.monthly?.generated_at),
      monthlyMethodology: text(raw.monthly?.methodology),
      trades: Array.isArray(tradeItems) ? tradeItems : [],
      tradesTotal: num(tradesBlock.total),
      tradesSource: text(tradesBlock.source),
      tradesGeneratedAt: text(tradesBlock.generated_at),
      tradesMethodology: text(tradesBlock.methodology),
      tradesNote: text(tradesBlock.note),
      seriesByPeriod: raw.series_by_period && typeof raw.series_by_period === 'object'
        ? Object.fromEntries(
          Object.entries(raw.series_by_period)
            .filter(([, block]) => block && typeof block === 'object')
            .map(([id, block]) => [id, mapPerPeriodBlock(block)]),
        )
        : null,
      note: text(raw.note),
    }
  }
  let fullReplay = null
  if (p.full_replay && typeof p.full_replay === 'object') {
    const fr = p.full_replay
    fullReplay = {
      source: text(fr.source),
      generated_at: text(fr.generated_at),
      data: fr.data && typeof fr.data === 'object' ? fr.data : fr,
    }
  }
  const status = text(p.status) || (backtesting ? 'ok' : 'error')
  return {
    status,
    approved_for_trading: false,
    warning: text(p.warning),
    generated_at: text(p.generated_at),
    source: text(p.source),
    reason: text(p.reason),
    backtesting,
    full_replay: fullReplay,
  }
}

export function classifyNormalInusual(values, value, minCount = 24) {
  const list = Array.isArray(values) ? values.filter((v) => isNum(v)) : []
  const count = list.length
  if (!isNum(value) || count < minCount) {
    return { label: 'Sin referencia', percentile: null, count }
  }
  const less = list.filter((v) => v < value).length
  const equal = list.filter((v) => v === value).length
  const percentile = ((less + 0.5 * equal) / count) * 100
  const label = percentile <= 5 || percentile >= 95 ? 'Inusual' : 'Normal'
  return { label, percentile, count }
}

function sortedKnownTrades(trades) {
  const list = Array.isArray(trades) ? trades : []
  return list
    .filter((t) => t && isNum(t.result_percent_of_capital))
    .map((t, index) => ({
      t,
      index,
      ms: parseUtcMs(t.close_ts) ?? parseUtcMs(t.entry_ts) ?? index,
    }))
    .sort((a, b) => a.ms - b.ms || a.index - b.index)
}

export function computeEquityDrawdown(trades) {
  const rows = sortedKnownTrades(trades)
  if (rows.length === 0) return { maxDrawdownPct: null, equity: [] }
  let cumulative = 0
  let peak = 0
  let maxDd = 0
  const series = []
  for (const { t } of rows) {
    cumulative += t.result_percent_of_capital
    peak = Math.max(peak, cumulative)
    const dd = peak - cumulative
    maxDd = Math.max(maxDd, dd)
    series.push({ ts: t.close_ts ?? t.entry_ts, cumulative, drawdown: dd })
  }
  return { maxDrawdownPct: maxDd, equity: series }
}

export function computeStagnation(trades) {
  const rows = sortedKnownTrades(trades)
  if (rows.length === 0) return { days: null, endTs: null, open: false }
  let cumulative = 0
  let peak = 0
  let underwaterStartMs = null
  let prevPeakMs = rows[0].ms
  let lastMs = rows[0].ms
  let longest = { days: 0, endTs: null, open: false }
  for (const { t, ms } of rows) {
    cumulative += t.result_percent_of_capital
    lastMs = ms
    if (cumulative > peak + 1e-12) {
      if (underwaterStartMs !== null) {
        const days = Math.max(0, (ms - underwaterStartMs) / DAY_MS)
        if (days >= longest.days) longest = { days, endTs: t.close_ts ?? null, open: false }
        underwaterStartMs = null
      }
      peak = cumulative
      prevPeakMs = ms
    } else if (cumulative < peak - 1e-12) {
      if (underwaterStartMs === null) underwaterStartMs = prevPeakMs
    } else {
      if (underwaterStartMs !== null) {
        const days = Math.max(0, (ms - underwaterStartMs) / DAY_MS)
        if (days >= longest.days) longest = { days, endTs: t.close_ts ?? null, open: false }
        underwaterStartMs = null
      }
      prevPeakMs = ms
    }
  }
  if (underwaterStartMs !== null) {
    const days = Math.max(0, (lastMs - underwaterStartMs) / DAY_MS)
    if (days >= longest.days) {
      longest = { days, endTs: rows[rows.length - 1].t.close_ts ?? null, open: true }
    }
  }
  return longest
}

export function computeLiveMetrics(closedTrades) {
  const closed = Array.isArray(closedTrades) ? closedTrades : []
  const known = closed.filter((t) => t && isNum(t.result_percent_of_capital))
  const results = known.map((t) => t.result_percent_of_capital)
  const wins = results.filter((r) => r > 0)
  const losses = results.filter((r) => r < 0)
  const grossWin = wins.reduce((a, b) => a + b, 0)
  const grossLoss = losses.reduce((a, b) => a + b, 0)
  const insufficientSample = known.length < 10
  const profitFactor = insufficientSample
    ? null
    : grossLoss < 0
      ? grossWin / Math.abs(grossLoss)
      : grossWin > 0
        ? Infinity
        : null
  const { maxDrawdownPct } = computeEquityDrawdown(closed)
  const stagnation = computeStagnation(closed)
  return {
    closedCount: closed.length,
    knownCount: known.length,
    incompleteCount: closed.length - known.length,
    noClosedTrades: closed.length === 0,
    insufficientSample,
    profitFactor,
    winRate: known.length > 0 ? (wins.length / known.length) * 100 : null,
    wins: wins.length,
    losses: losses.length,
    grossWin,
    grossLoss,
    avgWin: wins.length > 0 ? grossWin / wins.length : null,
    avgLoss: losses.length > 0 ? grossLoss / losses.length : null,
    maxDrawdownPct,
    stagnation,
  }
}

export function filterTradesBySide(trades, side) {
  const list = Array.isArray(trades) ? trades : []
  const want = side === 'long' || side === 'short' ? side : null
  if (!want) return list
  return list.filter((t) => normalizeSide(t?.side) === want)
}
