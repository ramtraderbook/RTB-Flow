/**
 * signalsCatalog.js — Catálogo de detectores de señales para el historial.
 *
 * Cada entrada define cómo detectar un EDGE (cambio de estado), no un estado continuo.
 * - extract(curr, prev) → { detail: '...' } si se detecta edge, null si no.
 * - Si prev == null NO emitir (evita flood al conectar por primera vez).
 *
 * Rutas de indicadores verificadas contra los componentes reales del proyecto:
 *   - indicators.orderflow.*
 *   - indicators.general.*
 *   - oi.* (slice propio en store, no dentro de indicators)
 *
 * CAMPOS OMITIDOS (no encontrados en componentes ni en backend export):
 *   - whale_burst_buy / whale_burst_sell → no existe en backend
 *   - whale_activity_{tf} → no existe en backend
 *   - naked_vpoc_detected (bool edge) → backend solo expone listas/nearest, no bool detected
 *
 * Módulos cubiertos: 3.0 (general) y 3.1 (orderflow).
 * Módulo 3.2 (depth) no incluido — sus alertas llegan por canal depthAlerts, no por indicators.
 */

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']
const PERIODS_BREAKOUT = ['daily', 'weekly', 'monthly', 'quarterly', 'semiannual', 'annual']
const PERIODS_TAP_IMPORTANT = ['weekly', 'monthly', 'quarterly', 'semiannual', 'annual']
const PERIODS_FALSE_BREAKOUT = ['daily', 'weekly', 'monthly']

// ── Types ─────────────────────────────────────────────────────────────────────

/**
 * Snapshot subset the detectors read from. Indicator values are genuinely
 * dynamic (hundreds of registry keys of mixed types), so the leaf maps are
 * intentionally `Record<string, any>`.
 */
export interface SignalSnapshot {
  indicators?: {
    general?: Record<string, any>
    orderflow?: Record<string, any>
    [module: string]: Record<string, any> | undefined
  } | null
  oi?: Record<string, any> | null
  [key: string]: any
}

/** Result returned by a detector when it fires an edge. */
export interface SignalDetectorResult {
  detail: string
}

/** A single edge detector in the catalog. */
export interface SignalCatalogEntry {
  id: string
  level: string
  module: string
  source: string
  label: string
  tf: string | null
  extract: (curr: SignalSnapshot, prev: SignalSnapshot | null) => SignalDetectorResult | null
}

// ── Helpers ───────────────────────────────────────────────────────────────────

/** European-formatted number (. thousands, , decimals) */
export function fmtNum(value: number | string | null | undefined, decimals = 2): string {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '?'
  return Number(value).toLocaleString('es-AR', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })
}

/** Lee un indicador anidado del snapshot: snapshot.indicators[module][key] */
function ind(snap: SignalSnapshot | null | undefined, module: string, key: string): any {
  return snap?.indicators?.[module]?.[key]
}

/** Lee del slice oi del snapshot (no está dentro de indicators) */
function oiField(snap: SignalSnapshot | null | undefined, key: string): any {
  return snap?.oi?.[key]
}

/** Devuelve true si el valor está definido (no null, undefined ni cadena vacía) */
function hasValue(v: unknown): boolean {
  return v != null && v !== ''
}

/**
 * Formatea una transición de estado.
 * Si prev tiene valor y es distinto del actual: "label: prev → curr"
 * Si prev no está definido: "label: curr"
 */
function formatTransition(label: string, prev: unknown, curr: unknown): string {
  if (hasValue(prev) && prev !== curr) return `${label}: ${prev} → ${curr}`
  return `${label}: ${curr}`
}

// ── Catálogo ──────────────────────────────────────────────────────────────────

export const signalsCatalog: SignalCatalogEntry[] = [

  // ═══════════════════════════════════════════════════════════════════
  // CRITICAL
  // ═══════════════════════════════════════════════════════════════════

  // sweep_detected con intensity STRONG o EXTREME (1 entrada combinada)
  {
    id: 'sweep_detected_strong_extreme',
    level: 'CRITICAL',
    module: '3.1',
    source: 'SweepDetector',
    label: 'Sweep STRONG/EXTREME detectado',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const wasActive = ind(prev, 'orderflow', 'sweep_detected')
      const isActive = ind(curr, 'orderflow', 'sweep_detected')
      const intensity = ind(curr, 'orderflow', 'sweep_intensity')
      // Edge: no estaba → está, con intensity fuerte
      if (!wasActive && isActive && (intensity === 'STRONG' || intensity === 'EXTREME')) {
        const dir = ind(curr, 'orderflow', 'sweep_direction') || '—'
        const vol = ind(curr, 'orderflow', 'sweep_volume')
        return { detail: `Dir: ${dir} | Intensidad: ${intensity}${vol != null ? ` | ${fmtNum(vol)} BTC` : ''}` }
      }
      return null
    },
  },

  // oi_flush LONG_LIQUIDATION
  {
    id: 'oi_flush_long_liquidation',
    level: 'CRITICAL',
    module: '3.0',
    source: 'OITracker',
    label: 'OI Flush — Liquidación de Longs',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const prevFlush = oiField(prev, 'flush')
      const currFlush = oiField(curr, 'flush')
      if (!currFlush?.detected) return null
      if (prevFlush?.detected && prevFlush?.direction === currFlush?.direction) return null
      if (currFlush.direction !== 'LONG_LIQUIDATION') return null
      return { detail: `Caída: -${fmtNum(currFlush.magnitude_pct)}% en ${currFlush.window_minutes ?? '?'}min` }
    },
  },

  // oi_flush SHORT_LIQUIDATION
  {
    id: 'oi_flush_short_liquidation',
    level: 'CRITICAL',
    module: '3.0',
    source: 'OITracker',
    label: 'OI Flush — Liquidación de Shorts',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const prevFlush = oiField(prev, 'flush')
      const currFlush = oiField(curr, 'flush')
      if (!currFlush?.detected) return null
      if (prevFlush?.detected && prevFlush?.direction === currFlush?.direction) return null
      if (currFlush.direction !== 'SHORT_LIQUIDATION') return null
      return { detail: `Caída: -${fmtNum(currFlush.magnitude_pct)}% en ${currFlush.window_minutes ?? '?'}min` }
    },
  },

  // liq_cascade_active (campo orderflow: liq_cascade_active)
  {
    id: 'liq_cascade_active',
    level: 'CRITICAL',
    module: '3.1',
    source: 'LiquidationsEngine',
    label: 'Cascade de liquidaciones activo',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const wasActive = ind(prev, 'orderflow', 'liq_cascade_active')
      const isActive = ind(curr, 'orderflow', 'liq_cascade_active')
      if (!wasActive && isActive) {
        const dir = ind(curr, 'orderflow', 'liq_cascade_direction') || '—'
        const count = ind(curr, 'orderflow', 'liq_cascade_count') ?? '?'
        const vol = ind(curr, 'orderflow', 'liq_cascade_volume')
        return { detail: `Dir: ${dir} | ${count} eventos${vol != null ? ` | ${fmtNum(vol)} BTC` : ''}` }
      }
      return null
    },
  },

  // liquidation_severity EXTREME ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `liq_severity_extreme_${tf}`,
    level: 'CRITICAL',
    module: '3.1',
    source: 'LiquidationsEngine',
    label: `Severidad liquidaciones EXTREME`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevSev = ind(prev, 'orderflow', `liq_severity_${tf}`)
      const currSev = ind(curr, 'orderflow', `liq_severity_${tf}`)
      if (prevSev === currSev || currSev !== 'EXTREME') return null
      const signal = ind(curr, 'orderflow', `liq_signal_${tf}`) || '—'
      return { detail: `Signal: ${signal}` }
    },
  })),

  // price_high_{period}_breakout CRITICAL ×6 períodos
  ...PERIODS_BREAKOUT.map((period) => ({
    id: `price_high_${period}_breakout`,
    level: 'CRITICAL',
    module: '3.0',
    source: 'PriceLevelTracker',
    label: `Breakout alto ${period}`,
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const wasBreak = ind(prev, 'general', `price_high_${period}_breakout`)
      const isBreak = ind(curr, 'general', `price_high_${period}_breakout`)
      if (!wasBreak && isBreak) {
        const prevHigh = ind(curr, 'general', `price_prev_high_${period}`)
        return { detail: `Sobre prev high${prevHigh != null ? `: $${fmtNum(prevHigh, 0)}` : ''}` }
      }
      return null
    },
  })),

  // price_low_{period}_breakout CRITICAL ×6 períodos
  ...PERIODS_BREAKOUT.map((period) => ({
    id: `price_low_${period}_breakout`,
    level: 'CRITICAL',
    module: '3.0',
    source: 'PriceLevelTracker',
    label: `Breakout bajo ${period}`,
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const wasBreak = ind(prev, 'general', `price_low_${period}_breakout`)
      const isBreak = ind(curr, 'general', `price_low_${period}_breakout`)
      if (!wasBreak && isBreak) {
        const prevLow = ind(curr, 'general', `price_prev_low_${period}`)
        return { detail: `Bajo prev low${prevLow != null ? `: $${fmtNum(prevLow, 0)}` : ''}` }
      }
      return null
    },
  })),

  // cvd_divergence BULLISH STRONG ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `cvd_divergence_bullish_strong_${tf}`,
    level: 'CRITICAL',
    module: '3.1',
    source: 'CVDCalculator',
    label: `CVD Divergencia ALCISTA FUERTE`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevDiv = ind(prev, 'orderflow', `cvd_divergence_${tf}`)
      const currDiv = ind(curr, 'orderflow', `cvd_divergence_${tf}`)
      const currStr = ind(curr, 'orderflow', `cvd_divergence_${tf}_strength`)
      if (currDiv !== 'BULLISH' || currStr !== 'STRONG') return null
      if (prevDiv === 'BULLISH') return null // no re-emitir si ya era BULLISH
      const barsAgo = ind(curr, 'orderflow', `cvd_divergence_${tf}_bars_ago`)
      return { detail: `Hace ${barsAgo ?? '?'} barras | CVD=${fmtNum(ind(curr, 'orderflow', `cvd_${tf}`))}` }
    },
  })),

  // cvd_divergence BEARISH STRONG ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `cvd_divergence_bearish_strong_${tf}`,
    level: 'CRITICAL',
    module: '3.1',
    source: 'CVDCalculator',
    label: `CVD Divergencia BAJISTA FUERTE`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevDiv = ind(prev, 'orderflow', `cvd_divergence_${tf}`)
      const currDiv = ind(curr, 'orderflow', `cvd_divergence_${tf}`)
      const currStr = ind(curr, 'orderflow', `cvd_divergence_${tf}_strength`)
      if (currDiv !== 'BEARISH' || currStr !== 'STRONG') return null
      if (prevDiv === 'BEARISH') return null
      const barsAgo = ind(curr, 'orderflow', `cvd_divergence_${tf}_bars_ago`)
      return { detail: `Hace ${barsAgo ?? '?'} barras | CVD=${fmtNum(ind(curr, 'orderflow', `cvd_${tf}`))}` }
    },
  })),

  // oi_divergence SHORT_SQUEEZE_RISK
  {
    id: 'oi_divergence_short_squeeze_risk',
    level: 'CRITICAL',
    module: '3.0',
    source: 'OITracker',
    label: 'OI Divergencia — Riesgo Short Squeeze',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const prevSig = oiField(prev, 'divergence')?.signal
      const currSig = oiField(curr, 'divergence')?.signal
      if (currSig !== 'SHORT_SQUEEZE_RISK' || prevSig === currSig) return null
      const d = oiField(curr, 'divergence')
      return { detail: `OI: ${fmtNum(d?.oi_change_pct)}% | Precio: ${fmtNum(d?.price_change_pct)}%` }
    },
  },

  // oi_divergence CAPITULATION
  {
    id: 'oi_divergence_capitulation',
    level: 'CRITICAL',
    module: '3.0',
    source: 'OITracker',
    label: 'OI Divergencia — Capitulación',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const prevSig = oiField(prev, 'divergence')?.signal
      const currSig = oiField(curr, 'divergence')?.signal
      if (currSig !== 'CAPITULATION' || prevSig === currSig) return null
      const d = oiField(curr, 'divergence')
      return { detail: `OI: ${fmtNum(d?.oi_change_pct)}% | Precio: ${fmtNum(d?.price_change_pct)}%` }
    },
  },

  // trapped_severity EXTREME ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `trapped_severity_extreme_${tf}`,
    level: 'CRITICAL',
    module: '3.1',
    source: 'TrappedTraders',
    label: `Traders atrapados EXTREME`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevSev = ind(prev, 'orderflow', `trapped_severity_${tf}`)
      const currSev = ind(curr, 'orderflow', `trapped_severity_${tf}`)
      if (prevSev === currSev || currSev !== 'EXTREME') return null
      const dominant = ind(curr, 'orderflow', `trapped_dominant_${tf}`) || '—'
      return { detail: `Dominante: ${dominant}` }
    },
  })),

  // volume_regime transición a EXPLOSIVE ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `volume_regime_explosive_${tf}`,
    level: 'CRITICAL',
    module: '3.0',
    source: 'VolumeAnalyzer',
    label: `Volumen EXPLOSIVE`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevReg = ind(prev, 'general', `volume_${tf}_regime`)
      const currReg = ind(curr, 'general', `volume_${tf}_regime`)
      if (prevReg === currReg || currReg !== 'EXPLOSIVE') return null
      const vol = ind(curr, 'general', `volume_${tf}`)
      const volStr = vol != null ? `${fmtNum(vol)} BTC` : '?'
      return { detail: `Vol: ${volStr}${hasValue(prevReg) ? ` (antes: ${prevReg})` : ''}` }
    },
  })),

  // absorption_buy ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `absorption_buy_${tf}`,
    level: 'CRITICAL',
    module: '3.1',
    source: 'AbsorptionDetector',
    label: `Absorción Compra`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const wasActive = ind(prev, 'orderflow', `absorption_buy_${tf}`)
      const isActive = ind(curr, 'orderflow', `absorption_buy_${tf}`)
      if (!wasActive && isActive) {
        const streak = ind(curr, 'orderflow', `absorption_buy_streak_${tf}`) ?? 0
        return { detail: `Streak: ${streak} barras` }
      }
      return null
    },
  })),

  // absorption_sell ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `absorption_sell_${tf}`,
    level: 'CRITICAL',
    module: '3.1',
    source: 'AbsorptionDetector',
    label: `Absorción Venta`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const wasActive = ind(prev, 'orderflow', `absorption_sell_${tf}`)
      const isActive = ind(curr, 'orderflow', `absorption_sell_${tf}`)
      if (!wasActive && isActive) {
        const streak = ind(curr, 'orderflow', `absorption_sell_streak_${tf}`) ?? 0
        return { detail: `Streak: ${streak} barras` }
      }
      return null
    },
  })),

  // imbalance_stacked_buy ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `imbalance_stacked_buy_${tf}`,
    level: 'CRITICAL',
    module: '3.1',
    source: 'ImbalanceDetector',
    label: `Imbalance Stacked BUY`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const wasStacked = ind(prev, 'orderflow', `imbalance_stacked_buy_${tf}`)
      const isStacked = ind(curr, 'orderflow', `imbalance_stacked_buy_${tf}`)
      if (!wasStacked && isStacked) {
        const count = ind(curr, 'orderflow', `imbalance_stacked_buy_count_${tf}`) ?? '?'
        return { detail: `${count} zonas apiladas` }
      }
      return null
    },
  })),

  // imbalance_stacked_sell ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `imbalance_stacked_sell_${tf}`,
    level: 'CRITICAL',
    module: '3.1',
    source: 'ImbalanceDetector',
    label: `Imbalance Stacked SELL`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const wasStacked = ind(prev, 'orderflow', `imbalance_stacked_sell_${tf}`)
      const isStacked = ind(curr, 'orderflow', `imbalance_stacked_sell_${tf}`)
      if (!wasStacked && isStacked) {
        const count = ind(curr, 'orderflow', `imbalance_stacked_sell_count_${tf}`) ?? '?'
        return { detail: `${count} zonas apiladas` }
      }
      return null
    },
  })),

  // ═══════════════════════════════════════════════════════════════════
  // IMPORTANT
  // ═══════════════════════════════════════════════════════════════════

  // cvd_divergence BULLISH WEAK ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `cvd_divergence_bullish_weak_${tf}`,
    level: 'IMPORTANT',
    module: '3.1',
    source: 'CVDCalculator',
    label: `CVD Divergencia ALCISTA débil`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevDiv = ind(prev, 'orderflow', `cvd_divergence_${tf}`)
      const currDiv = ind(curr, 'orderflow', `cvd_divergence_${tf}`)
      const currStr = ind(curr, 'orderflow', `cvd_divergence_${tf}_strength`)
      if (currDiv !== 'BULLISH' || currStr !== 'WEAK') return null
      if (prevDiv === 'BULLISH') return null
      const barsAgo = ind(curr, 'orderflow', `cvd_divergence_${tf}_bars_ago`)
      return { detail: `Hace ${barsAgo ?? '?'} barras` }
    },
  })),

  // cvd_divergence BEARISH WEAK ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `cvd_divergence_bearish_weak_${tf}`,
    level: 'IMPORTANT',
    module: '3.1',
    source: 'CVDCalculator',
    label: `CVD Divergencia BAJISTA débil`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevDiv = ind(prev, 'orderflow', `cvd_divergence_${tf}`)
      const currDiv = ind(curr, 'orderflow', `cvd_divergence_${tf}`)
      const currStr = ind(curr, 'orderflow', `cvd_divergence_${tf}_strength`)
      if (currDiv !== 'BEARISH' || currStr !== 'WEAK') return null
      if (prevDiv === 'BEARISH') return null
      const barsAgo = ind(curr, 'orderflow', `cvd_divergence_${tf}_bars_ago`)
      return { detail: `Hace ${barsAgo ?? '?'} barras` }
    },
  })),

  // oi_divergence TREND_CONFIRM
  {
    id: 'oi_divergence_trend_confirm',
    level: 'IMPORTANT',
    module: '3.0',
    source: 'OITracker',
    label: 'OI Divergencia — Tendencia Confirmada',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const prevSig = oiField(prev, 'divergence')?.signal
      const currSig = oiField(curr, 'divergence')?.signal
      if (currSig !== 'TREND_CONFIRM' || prevSig === currSig) return null
      const d = oiField(curr, 'divergence')
      return { detail: `OI: +${fmtNum(d?.oi_change_pct)}% | Precio: +${fmtNum(d?.price_change_pct)}%` }
    },
  },

  // oi_divergence SHORT_COVERING
  {
    id: 'oi_divergence_short_covering',
    level: 'IMPORTANT',
    module: '3.0',
    source: 'OITracker',
    label: 'OI Divergencia — Short Covering',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const prevSig = oiField(prev, 'divergence')?.signal
      const currSig = oiField(curr, 'divergence')?.signal
      if (currSig !== 'SHORT_COVERING' || prevSig === currSig) return null
      const d = oiField(curr, 'divergence')
      return { detail: `OI: ${fmtNum(d?.oi_change_pct)}% | Precio: +${fmtNum(d?.price_change_pct)}%` }
    },
  },

  // oi_alignment BULLISH ×5 TFs (campo orderflow: oi_alignment_{tf} = 'BULLISH')
  // Nota: oi_alignment_{tf} es string según oi_signals.py — "BULLISH" o "BEARISH" o null
  ...TIMEFRAMES.map((tf) => ({
    id: `oi_alignment_bullish_${tf}`,
    level: 'IMPORTANT',
    module: '3.1',
    source: 'OISignals',
    label: `OI Alignment BULLISH`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevVal = ind(prev, 'orderflow', `oi_alignment_${tf}`)
      const currVal = ind(curr, 'orderflow', `oi_alignment_${tf}`)
      if (currVal !== 'BULLISH' || prevVal === 'BULLISH') return null
      return { detail: `Triple alineación OI+Delta+Precio alcista` }
    },
  })),

  // oi_alignment BEARISH ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `oi_alignment_bearish_${tf}`,
    level: 'IMPORTANT',
    module: '3.1',
    source: 'OISignals',
    label: `OI Alignment BEARISH`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevVal = ind(prev, 'orderflow', `oi_alignment_${tf}`)
      const currVal = ind(curr, 'orderflow', `oi_alignment_${tf}`)
      if (currVal !== 'BEARISH' || prevVal === 'BEARISH') return null
      return { detail: `Triple alineación OI+Delta+Precio bajista` }
    },
  })),

  // liq_signal LONG_SQUEEZE ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `liq_signal_long_squeeze_${tf}`,
    level: 'IMPORTANT',
    module: '3.1',
    source: 'LiquidationsEngine',
    label: `Liquidaciones Long Squeeze`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevSig = ind(prev, 'orderflow', `liq_signal_${tf}`)
      const currSig = ind(curr, 'orderflow', `liq_signal_${tf}`)
      if (currSig !== 'LONG_SQUEEZE' || prevSig === currSig) return null
      const ready = ind(curr, 'orderflow', `liq_readiness_${tf}`)
      return { detail: hasValue(ready) ? `Readiness: ${ready}` : '' }
    },
  })),

  // liq_signal SHORT_SQUEEZE ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `liq_signal_short_squeeze_${tf}`,
    level: 'IMPORTANT',
    module: '3.1',
    source: 'LiquidationsEngine',
    label: `Liquidaciones Short Squeeze`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevSig = ind(prev, 'orderflow', `liq_signal_${tf}`)
      const currSig = ind(curr, 'orderflow', `liq_signal_${tf}`)
      if (currSig !== 'SHORT_SQUEEZE' || prevSig === currSig) return null
      const ready = ind(curr, 'orderflow', `liq_readiness_${tf}`)
      return { detail: hasValue(ready) ? `Readiness: ${ready}` : '' }
    },
  })),

  // net_divergence BULLISH (campo general: net_divergence.signal)
  // Señal "WHALES_BUYING_DIP" mapeada a BULLISH (según NetPositionTable)
  {
    id: 'net_position_divergence_bullish',
    level: 'IMPORTANT',
    module: '3.0',
    source: 'NetPositionTracker',
    label: 'Top Traders — Whales Comprando Dip',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const prevSig = ind(prev, 'general', 'net_divergence')?.signal
      const currSig = ind(curr, 'general', 'net_divergence')?.signal
      if (currSig !== 'WHALES_BUYING_DIP' || prevSig === currSig) return null
      const d = ind(curr, 'general', 'net_divergence')
      return { detail: `Ratio: ${fmtNum(d?.ratio_change, 3)} | Precio: ${fmtNum(d?.price_change_pct)}%` }
    },
  },

  // net_divergence BEARISH (campo: WHALES_SELLING_PUMP)
  {
    id: 'net_position_divergence_bearish',
    level: 'IMPORTANT',
    module: '3.0',
    source: 'NetPositionTracker',
    label: 'Top Traders — Whales Vendiendo Pump',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const prevSig = ind(prev, 'general', 'net_divergence')?.signal
      const currSig = ind(curr, 'general', 'net_divergence')?.signal
      if (currSig !== 'WHALES_SELLING_PUMP' || prevSig === currSig) return null
      const d = ind(curr, 'general', 'net_divergence')
      return { detail: `Ratio: ${fmtNum(d?.ratio_change, 3)} | Precio: ${fmtNum(d?.price_change_pct)}%` }
    },
  },

  // trades_vol_divergence WHALE ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `trades_vol_divergence_whale_${tf}`,
    level: 'IMPORTANT',
    module: '3.0',
    source: 'TradeActivityAnalyzer',
    label: `Divergencia WHALE detectada`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevVal = ind(prev, 'general', `trades_${tf}_vol_divergence`)
      const currVal = ind(curr, 'general', `trades_${tf}_vol_divergence`)
      if (currVal !== 'WHALE' || prevVal === 'WHALE') return null
      const regime = ind(curr, 'general', `trades_${tf}_regime`) || '—'
      return { detail: `Regime: ${regime}` }
    },
  })),

  // trapped_severity STRONG ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `trapped_severity_strong_${tf}`,
    level: 'IMPORTANT',
    module: '3.1',
    source: 'TrappedTraders',
    label: `Traders atrapados STRONG`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevSev = ind(prev, 'orderflow', `trapped_severity_${tf}`)
      const currSev = ind(curr, 'orderflow', `trapped_severity_${tf}`)
      if (prevSev === currSev || currSev !== 'STRONG') return null
      const dominant = ind(curr, 'orderflow', `trapped_dominant_${tf}`) || '—'
      return { detail: `Dominante: ${dominant}` }
    },
  })),

  // volume_unusual ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `volume_unusual_${tf}`,
    level: 'IMPORTANT',
    module: '3.0',
    source: 'VolumeAnalyzer',
    label: `Volumen inusual (spike)`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const wasUnusual = ind(prev, 'general', `volume_${tf}_unusual`)
      const isUnusual = ind(curr, 'general', `volume_${tf}_unusual`)
      if (!wasUnusual && isUnusual) {
        const zscore = ind(curr, 'general', `volume_${tf}_zscore`)
        const pct = ind(curr, 'general', `volume_${tf}_percentile`)
        return { detail: `Z: ${fmtNum(zscore, 1)}σ | P${pct ?? '?'}` }
      }
      return null
    },
  })),

  // trades_unusual ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `trades_unusual_${tf}`,
    level: 'IMPORTANT',
    module: '3.0',
    source: 'TradeActivityAnalyzer',
    label: `Trades inusuales (spike)`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const wasUnusual = ind(prev, 'general', `trades_${tf}_unusual`)
      const isUnusual = ind(curr, 'general', `trades_${tf}_unusual`)
      if (!wasUnusual && isUnusual) {
        const zscore = ind(curr, 'general', `trades_${tf}_zscore`)
        const pct = ind(curr, 'general', `trades_${tf}_percentile`)
        return { detail: `Z: ${fmtNum(zscore, 1)}σ | P${pct ?? '?'}` }
      }
      return null
    },
  })),

  // imbalance_dominant BUY ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `imbalance_dominant_buy_${tf}`,
    level: 'IMPORTANT',
    module: '3.1',
    source: 'ImbalanceDetector',
    label: `Imbalance dominante BUY`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevDom = ind(prev, 'orderflow', `imbalance_dominant_${tf}`)
      const currDom = ind(curr, 'orderflow', `imbalance_dominant_${tf}`)
      if (currDom !== 'BUY' || prevDom === 'BUY') return null
      return { detail: `Dominancia compra activa` }
    },
  })),

  // imbalance_dominant SELL ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `imbalance_dominant_sell_${tf}`,
    level: 'IMPORTANT',
    module: '3.1',
    source: 'ImbalanceDetector',
    label: `Imbalance dominante SELL`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevDom = ind(prev, 'orderflow', `imbalance_dominant_${tf}`)
      const currDom = ind(curr, 'orderflow', `imbalance_dominant_${tf}`)
      if (currDom !== 'SELL' || prevDom === 'SELL') return null
      return { detail: `Dominancia venta activa` }
    },
  })),

  // liq_severity HIGH ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `liq_severity_high_${tf}`,
    level: 'IMPORTANT',
    module: '3.1',
    source: 'LiquidationsEngine',
    label: `Severidad liquidaciones HIGH`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevSev = ind(prev, 'orderflow', `liq_severity_${tf}`)
      const currSev = ind(curr, 'orderflow', `liq_severity_${tf}`)
      if (prevSev === currSev || currSev !== 'HIGH') return null
      const signal = ind(curr, 'orderflow', `liq_signal_${tf}`) || '—'
      return { detail: `Signal: ${signal}` }
    },
  })),

  // price tap IMPORTANT — weekly, monthly, quarterly, semiannual, annual (high)
  ...PERIODS_TAP_IMPORTANT.map((period) => ({
    id: `price_high_${period}_tap`,
    level: 'IMPORTANT',
    module: '3.0',
    source: 'PriceLevelTracker',
    label: `Tap en máximo ${period}`,
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const wasTap = ind(prev, 'general', `price_high_${period}_tap`)
      const isTap = ind(curr, 'general', `price_high_${period}_tap`)
      if (!wasTap && isTap) {
        const level = ind(curr, 'general', `price_prev_high_${period}`)
        return { detail: `Nivel: ${level != null ? `$${fmtNum(level, 0)}` : '?'}` }
      }
      return null
    },
  })),

  // price tap IMPORTANT — weekly, monthly, quarterly, semiannual, annual (low)
  ...PERIODS_TAP_IMPORTANT.map((period) => ({
    id: `price_low_${period}_tap`,
    level: 'IMPORTANT',
    module: '3.0',
    source: 'PriceLevelTracker',
    label: `Tap en mínimo ${period}`,
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const wasTap = ind(prev, 'general', `price_low_${period}_tap`)
      const isTap = ind(curr, 'general', `price_low_${period}_tap`)
      if (!wasTap && isTap) {
        const level = ind(curr, 'general', `price_prev_low_${period}`)
        return { detail: `Nivel: ${level != null ? `$${fmtNum(level, 0)}` : '?'}` }
      }
      return null
    },
  })),

  // price false breakout high IMPORTANT — daily, weekly, monthly
  ...PERIODS_FALSE_BREAKOUT.map((period) => ({
    id: `price_high_${period}_breakout_false`,
    level: 'IMPORTANT',
    module: '3.0',
    source: 'PriceLevelTracker',
    label: `False breakout alto ${period}`,
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const wasFalse = ind(prev, 'general', `price_high_${period}_breakout_false`)
      const isFalse = ind(curr, 'general', `price_high_${period}_breakout_false`)
      if (!wasFalse && isFalse) {
        return { detail: `Rechazo en prev high ${period}` }
      }
      return null
    },
  })),

  // price false breakout low IMPORTANT — daily, weekly, monthly
  ...PERIODS_FALSE_BREAKOUT.map((period) => ({
    id: `price_low_${period}_breakout_false`,
    level: 'IMPORTANT',
    module: '3.0',
    source: 'PriceLevelTracker',
    label: `False breakout bajo ${period}`,
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const wasFalse = ind(prev, 'general', `price_low_${period}_breakout_false`)
      const isFalse = ind(curr, 'general', `price_low_${period}_breakout_false`)
      if (!wasFalse && isFalse) {
        return { detail: `Rechazo en prev low ${period}` }
      }
      return null
    },
  })),

  // level_rejection_long
  {
    id: 'level_rejection_long',
    level: 'IMPORTANT',
    module: '3.1',
    source: 'LevelRejection',
    label: 'Rechazo en nivel — Soporte (Long)',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const wasLong = ind(prev, 'orderflow', 'level_rejection_long')
      const isLong = ind(curr, 'orderflow', 'level_rejection_long')
      if (!wasLong && isLong) {
        const type = ind(curr, 'orderflow', 'level_rejection_type') || '—'
        const level = ind(curr, 'orderflow', 'level_rejection_level')
        return { detail: `Tipo: ${type}${level != null ? ` @ $${fmtNum(level, 0)}` : ''}` }
      }
      return null
    },
  },

  // level_rejection_short
  {
    id: 'level_rejection_short',
    level: 'IMPORTANT',
    module: '3.1',
    source: 'LevelRejection',
    label: 'Rechazo en nivel — Resistencia (Short)',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const wasShort = ind(prev, 'orderflow', 'level_rejection_short')
      const isShort = ind(curr, 'orderflow', 'level_rejection_short')
      if (!wasShort && isShort) {
        const type = ind(curr, 'orderflow', 'level_rejection_type') || '—'
        const level = ind(curr, 'orderflow', 'level_rejection_level')
        return { detail: `Tipo: ${type}${level != null ? ` @ $${fmtNum(level, 0)}` : ''}` }
      }
      return null
    },
  },

  // volume_regime HIGH ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `volume_regime_high_${tf}`,
    level: 'IMPORTANT',
    module: '3.0',
    source: 'VolumeAnalyzer',
    label: `Volumen HIGH`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevReg = ind(prev, 'general', `volume_${tf}_regime`)
      const currReg = ind(curr, 'general', `volume_${tf}_regime`)
      if (prevReg === currReg || currReg !== 'HIGH') return null
      return { detail: formatTransition('Régimen', prevReg, 'HIGH') }
    },
  })),

  // volume_increasing SURGE ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `volume_increasing_surge_${tf}`,
    level: 'INFO',
    module: '3.0',
    source: 'VolumeAnalyzer',
    label: `Volumen SURGE`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevVal = ind(prev, 'general', `volume_${tf}_increasing`)
      const currVal = ind(curr, 'general', `volume_${tf}_increasing`)
      if (currVal !== 'SURGE' || prevVal === 'SURGE') return null
      return { detail: formatTransition('Tendencia', prevVal, 'SURGE') }
    },
  })),

  // volume_increasing DRY ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `volume_increasing_dry_${tf}`,
    level: 'INFO',
    module: '3.0',
    source: 'VolumeAnalyzer',
    label: `Volumen DRY (secándose)`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevVal = ind(prev, 'general', `volume_${tf}_increasing`)
      const currVal = ind(curr, 'general', `volume_${tf}_increasing`)
      if (currVal !== 'DRY' || prevVal === 'DRY') return null
      return { detail: formatTransition('Tendencia', prevVal, 'DRY') }
    },
  })),

  // trades_increasing SURGE ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `trades_increasing_surge_${tf}`,
    level: 'INFO',
    module: '3.0',
    source: 'TradeActivityAnalyzer',
    label: `Actividad trades SURGE`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevVal = ind(prev, 'general', `trades_${tf}_increasing`)
      const currVal = ind(curr, 'general', `trades_${tf}_increasing`)
      if (currVal !== 'SURGE' || prevVal === 'SURGE') return null
      return { detail: formatTransition('Actividad', prevVal, 'SURGE') }
    },
  })),

  // trades_increasing DRY ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `trades_increasing_dry_${tf}`,
    level: 'INFO',
    module: '3.0',
    source: 'TradeActivityAnalyzer',
    label: `Actividad trades DRY`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevVal = ind(prev, 'general', `trades_${tf}_increasing`)
      const currVal = ind(curr, 'general', `trades_${tf}_increasing`)
      if (currVal !== 'DRY' || prevVal === 'DRY') return null
      return { detail: formatTransition('Actividad', prevVal, 'DRY') }
    },
  })),

  // volume_regime DEAD ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `volume_regime_dead_${tf}`,
    level: 'INFO',
    module: '3.0',
    source: 'VolumeAnalyzer',
    label: `Volumen DEAD (mercado muerto)`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevReg = ind(prev, 'general', `volume_${tf}_regime`)
      const currReg = ind(curr, 'general', `volume_${tf}_regime`)
      if (prevReg === currReg || currReg !== 'DEAD') return null
      return { detail: formatTransition('Régimen', prevReg, 'DEAD') }
    },
  })),

  // volume_regime LOW ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `volume_regime_low_${tf}`,
    level: 'INFO',
    module: '3.0',
    source: 'VolumeAnalyzer',
    label: `Volumen LOW`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevReg = ind(prev, 'general', `volume_${tf}_regime`)
      const currReg = ind(curr, 'general', `volume_${tf}_regime`)
      if (prevReg === currReg || currReg !== 'LOW') return null
      return { detail: formatTransition('Régimen', prevReg, 'LOW') }
    },
  })),

  // trades_regime FRENZY ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `trades_regime_frenzy_${tf}`,
    level: 'INFO',
    module: '3.0',
    source: 'TradeActivityAnalyzer',
    label: `Actividad trades FRENZY`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevReg = ind(prev, 'general', `trades_${tf}_regime`)
      const currReg = ind(curr, 'general', `trades_${tf}_regime`)
      if (prevReg === currReg || currReg !== 'FRENZY') return null
      return { detail: formatTransition('Régimen', prevReg, 'FRENZY') }
    },
  })),

  // trades_regime QUIET ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `trades_regime_quiet_${tf}`,
    level: 'INFO',
    module: '3.0',
    source: 'TradeActivityAnalyzer',
    label: `Actividad trades QUIET`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevReg = ind(prev, 'general', `trades_${tf}_regime`)
      const currReg = ind(curr, 'general', `trades_${tf}_regime`)
      if (prevReg === currReg || currReg !== 'QUIET') return null
      return { detail: formatTransition('Régimen', prevReg, 'QUIET') }
    },
  })),

  // trades_regime DEAD ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `trades_regime_dead_${tf}`,
    level: 'INFO',
    module: '3.0',
    source: 'TradeActivityAnalyzer',
    label: `Actividad trades DEAD`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevReg = ind(prev, 'general', `trades_${tf}_regime`)
      const currReg = ind(curr, 'general', `trades_${tf}_regime`)
      if (prevReg === currReg || currReg !== 'DEAD') return null
      return { detail: formatTransition('Régimen', prevReg, 'DEAD') }
    },
  })),

  // oi_trend_1h cambio
  {
    id: 'oi_trend_1h_change',
    level: 'INFO',
    module: '3.0',
    source: 'OITracker',
    label: 'OI Tendencia 1h — cambio',
    tf: '1h',
    extract(curr, prev) {
      if (!prev) return null
      // trend vive en slice oi, no en indicators
      const prevTrend = oiField(prev, 'trend_1h')
      const currTrend = oiField(curr, 'trend_1h')
      if (!currTrend || prevTrend === currTrend) return null
      return { detail: formatTransition('Tendencia OI 1h', prevTrend, currTrend) }
    },
  },

  // oi_trend_4h cambio
  {
    id: 'oi_trend_4h_change',
    level: 'INFO',
    module: '3.0',
    source: 'OITracker',
    label: 'OI Tendencia 4h — cambio',
    tf: '4h',
    extract(curr, prev) {
      if (!prev) return null
      const prevTrend = oiField(prev, 'trend_4h')
      const currTrend = oiField(curr, 'trend_4h')
      if (!currTrend || prevTrend === currTrend) return null
      return { detail: formatTransition('Tendencia OI 4h', prevTrend, currTrend) }
    },
  },

  // delta_dominance cambio ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `delta_dominance_change_${tf}`,
    level: 'INFO',
    module: '3.1',
    source: 'DeltaCalculator',
    label: `Delta dominancia — cambio`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevDom = ind(prev, 'orderflow', `delta_dominance_${tf}`)
      const currDom = ind(curr, 'orderflow', `delta_dominance_${tf}`)
      if (!currDom || prevDom === currDom) return null
      return { detail: formatTransition('Dominancia', prevDom, currDom) }
    },
  })),

  // cvd_direction cambio ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `cvd_direction_change_${tf}`,
    level: 'INFO',
    module: '3.1',
    source: 'CVDCalculator',
    label: `CVD Dirección — cambio`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevDir = ind(prev, 'orderflow', `cvd_direction_${tf}`)
      const currDir = ind(curr, 'orderflow', `cvd_direction_${tf}`)
      if (!currDir || prevDir === currDir) return null
      return { detail: formatTransition('Dirección CVD', prevDir, currDir) }
    },
  })),

  // trades_vol_divergence RETAIL ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `trades_vol_divergence_retail_${tf}`,
    level: 'INFO',
    module: '3.0',
    source: 'TradeActivityAnalyzer',
    label: `Divergencia RETAIL detectada`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevVal = ind(prev, 'general', `trades_${tf}_vol_divergence`)
      const currVal = ind(curr, 'general', `trades_${tf}_vol_divergence`)
      if (currVal !== 'RETAIL' || prevVal === 'RETAIL') return null
      const regime = ind(curr, 'general', `trades_${tf}_regime`) || '—'
      return { detail: `Regime: ${regime}` }
    },
  })),

  // price tap daily high
  {
    id: 'price_high_daily_tap',
    level: 'INFO',
    module: '3.0',
    source: 'PriceLevelTracker',
    label: 'Tap en máximo diario',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const wasTap = ind(prev, 'general', 'price_high_daily_tap')
      const isTap = ind(curr, 'general', 'price_high_daily_tap')
      if (!wasTap && isTap) {
        const level = ind(curr, 'general', 'price_prev_high_daily')
        return { detail: `Nivel: ${level != null ? `$${fmtNum(level, 0)}` : '?'}` }
      }
      return null
    },
  },

  // price tap daily low
  {
    id: 'price_low_daily_tap',
    level: 'INFO',
    module: '3.0',
    source: 'PriceLevelTracker',
    label: 'Tap en mínimo diario',
    tf: null,
    extract(curr, prev) {
      if (!prev) return null
      const wasTap = ind(prev, 'general', 'price_low_daily_tap')
      const isTap = ind(curr, 'general', 'price_low_daily_tap')
      if (!wasTap && isTap) {
        const level = ind(curr, 'general', 'price_prev_low_daily')
        return { detail: `Nivel: ${level != null ? `$${fmtNum(level, 0)}` : '?'}` }
      }
      return null
    },
  },

  // trapped_severity NORMAL ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `trapped_severity_normal_${tf}`,
    level: 'INFO',
    module: '3.1',
    source: 'TrappedTraders',
    label: `Traders atrapados NORMAL`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevSev = ind(prev, 'orderflow', `trapped_severity_${tf}`)
      const currSev = ind(curr, 'orderflow', `trapped_severity_${tf}`)
      if (prevSev === currSev || currSev !== 'NORMAL') return null
      return { detail: formatTransition('Severidad', prevSev, 'NORMAL') }
    },
  })),

  // trapped_severity WEAK ×5 TFs
  ...TIMEFRAMES.map((tf) => ({
    id: `trapped_severity_weak_${tf}`,
    level: 'INFO',
    module: '3.1',
    source: 'TrappedTraders',
    label: `Traders atrapados WEAK`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const prevSev = ind(prev, 'orderflow', `trapped_severity_${tf}`)
      const currSev = ind(curr, 'orderflow', `trapped_severity_${tf}`)
      if (prevSev === currSev || currSev !== 'WEAK') return null
      return { detail: formatTransition('Severidad', prevSev, 'WEAK') }
    },
  })),

  // oi_squeeze ×5 TFs (campo orderflow: oi_squeeze_{tf})
  ...TIMEFRAMES.map((tf) => ({
    id: `oi_squeeze_${tf}`,
    level: 'INFO',
    module: '3.1',
    source: 'OISignals',
    label: `OI Squeeze detectado`,
    tf,
    extract(curr, prev) {
      if (!prev) return null
      const wasActive = ind(prev, 'orderflow', `oi_squeeze_${tf}`)
      const isActive = ind(curr, 'orderflow', `oi_squeeze_${tf}`)
      if (!wasActive && isActive) {
        const bars = ind(curr, 'orderflow', `oi_squeeze_${tf}_bars`) ?? 0
        return { detail: `${bars} barras de squeeze acumuladas` }
      }
      return null
    },
  })),

]

export default signalsCatalog
