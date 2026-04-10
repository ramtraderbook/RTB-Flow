import { useEffect, useRef } from 'react'
import useStore from './useStore'
import useBacktestStore from './useBacktestStore'

const WS_URL = import.meta.env.VITE_WS_URL || 'ws://localhost:8000/api/ws'
const RECONNECT_DELAY = 3000

// ── Normalización backend → store ────────────────────────────────────────────
// El backend usa nombres distintos a los del store. Mapeamos aquí.

function normalizePrice(d) {
  return {
    last: d.price ?? 0,
    mark: d.mark_price ?? 0,
    funding_rate: d.funding_rate ?? 0,
    next_funding: d.next_funding_time ?? 0,
  }
}

function normalizeDelta(d) {
  return {
    timeframe: d.timeframe,
    delta: d.delta ?? 0,
    delta_cumulative: d.delta_cumulative ?? 0,
    vwap: d.vwap ?? 0,
    buy_vol: d.buy_volume ?? d.buy_vol ?? 0,
    sell_vol: d.sell_volume ?? d.sell_vol ?? 0,
    period_start: d.period_start ?? 0,
  }
}

function normalizeOI(d) {
  return {
    value: d.oi_current ?? d.oi ?? 0,
    trend_1h: d.oi_trend_1h ?? 'flat',
    trend_4h: d.oi_trend_4h ?? 'flat',
    change_1h_pct: d.oi_change_1h_pct ?? null,
    change_4h_pct: d.oi_change_4h_pct ?? null,
    change_day_pct: d.oi_change_day_pct ?? null,
    high_24h: d.oi_high_24h ?? 0,
    low_24h: d.oi_low_24h ?? 0,
    percentile_24h: d.oi_percentile_24h ?? 50,
    percentile_week: d.oi_percentile_week ?? null,
    divergence: d.oi_divergence ?? { type: 'NEUTRAL', signal: 'NEUTRAL', oi_change_pct: 0, price_change_pct: 0 },
    flush: d.oi_flush ?? { detected: false, magnitude_pct: 0, direction: null, window_minutes: 0 },
    timestamp: d.timestamp ?? 0,
  }
}

function normalizeTrade(d) {
  return {
    price: d.price ?? 0,
    quantity: d.qty ?? d.quantity ?? 0,
    side: d.side ?? '',
    type: d.category ?? d.type ?? '',
    timestamp: d.ts ?? d.timestamp ?? Date.now(),
  }
}

function normalizeLiquidation(d) {
  return {
    price: d.price ?? 0,
    quantity: d.qty ?? d.quantity ?? 0,
    side: d.side ?? '',
    liq_type: d.liq_type ?? d.liquidation_type ?? '',
    pressure: d.pressure ?? '',
    signal: d.signal ?? '',
    raw_signal: d.raw_signal ?? d.signal ?? '',
    severity: d.severity ?? 'WARMING_UP',
    context: d.context ?? 'NEUTRAL',
    raw_context: d.raw_context ?? 'NEUTRAL',
    dominant: d.dominant ?? '',
    raw_dominant: d.raw_dominant ?? d.dominant ?? '',
    window_label: d.window_label ?? '',
    total_count: d.total_count ?? 0,
    total_value_usd: d.total_value_usd ?? 0,
    imbalance_pct: d.imbalance_pct ?? 0,
    cascade_active: d.cascade_active ?? false,
    cascade_direction: d.cascade_direction ?? null,
    cascade_count: d.cascade_count ?? 0,
    cascade_volume: d.cascade_volume ?? 0,
    readiness: d.readiness ?? d.summary_readiness ?? 'warming_up',
    confidence_score: d.confidence_score ?? d.summary_confidence_score ?? 0,
    summary_readiness: d.summary_readiness ?? null,
    summary_signal: d.summary_signal ?? null,
    summary_context: d.summary_context ?? null,
    summary_severity: d.summary_severity ?? null,
    value_usd: d.value_usd ?? 0,
    timestamp: d.ts ?? d.timestamp ?? Date.now(),
  }
}

// ── Hook ─────────────────────────────────────────────────────────────────────

export default function useWebSocket() {
  const wsRef = useRef(null)
  const reconnectTimer = useRef(null)

  const connect = () => {
    if (wsRef.current?.readyState === WebSocket.OPEN) return

    try {
      const ws = new WebSocket(WS_URL)
      wsRef.current = ws

      ws.onopen = () => {
        console.log('[WS] Conectado a', WS_URL)
        useStore.getState().setConnected(true)
        if (reconnectTimer.current) {
          clearTimeout(reconnectTimer.current)
          reconnectTimer.current = null
        }
      }

      ws.onclose = () => {
        console.log('[WS] Desconectado, reconectando en 3s...')
        useStore.getState().setConnected(false)
        reconnectTimer.current = setTimeout(connect, RECONNECT_DELAY)
      }

      ws.onerror = () => {
        console.error('[WS] Error de conexión a', WS_URL)
      }

      ws.onmessage = (event) => {
        let msg
        try {
          msg = JSON.parse(event.data)
        } catch (err) {
          console.error('[WS] JSON.parse error:', err, 'Data preview:', event.data.substring(0, 100))
          return
        }

        // Backend siempre envía {"type": "...", "data": {...}}
        const { type, data } = msg
        if (!type || data === undefined) return

        const s = useStore.getState()

        switch (type) {
          case 'price':
            s.updatePrice(normalizePrice(data))
            break

          case 'delta_update': {
            const nd = normalizeDelta(data)
            s.updateMetrics(nd.timeframe, nd)
            break
          }

          case 'vwap_update':
            s.updateMetrics(data.timeframe, { vwap: data.vwap ?? 0 })
            break

          case 'oi_update':
            s.updateOI(normalizeOI(data))
            break

          case 'dom_update':
            s.updateDOM(data)
            break

          case 'trade':
            s.addAggressiveOrder(normalizeTrade(data))
            break

          case 'liquidation':
            s.addLiquidation(normalizeLiquidation(data))
            break

          case 'indicator_update':
            // data is { general: {...}, orderflow: {...}, depth: {...} }
            // or could be just { indicators: {...} }
            console.log('[WS] indicator_update keys:', Object.keys(data),
              'general keys count:', data.general ? Object.keys(data.general).length : 0
            )
            if (data.general || data.orderflow || data.depth) {
              s.loadIndicators(data)  // loadIndicators now handles nested modules
            } else if (data.indicators) {
              s.loadIndicators({ general: data.indicators })
            } else {
              // Legacy: flat dict → put in general
              s.updateIndicators({ general: data })
            }
            break

          case 'orderflow_absorption':
          case 'orderflow_squeeze':
          case 'orderflow_cascade':
          case 'orderflow_sweep':
            // Store as alert in the store
            s.addOrderflowAlert({ type, data, timestamp: Date.now() })
            break

          case 'depth_alert':
            s.addDepthAlert({ type: data.alert_type, data, timestamp: Date.now() })
            break

          case 'signal':
            s.addSignal({ ...data, timestamp: data.timestamp || Date.now() })
            break

          case 'signal_engine_status':
            s.updateSignalEngine(data)
            break

          case 'generator_progress':
            s.updateGeneratorProgress(data)
            break

          case 'backtest_progress':
            useBacktestStore.getState().syncProgress(data)
            break

          case 'snapshot': {
            const snap = {}

            // Precio (en snapshot, price es el float directo, no un objeto)
            snap.price = normalizePrice({
              price: data.price,
              mark_price: data.mark_price,
              funding_rate: data.funding_rate,
              next_funding_time: data.next_funding_time,
            })

            // OI
            if (data.oi) snap.oi = normalizeOI(data.oi)

            // DOM
            if (data.dom) snap.dom = data.dom

            // Métricas: el snapshot devuelve {tf: {timeframe, delta, ...}}
            if (data.metrics) {
              snap.metrics = {}
              for (const [tf, val] of Object.entries(data.metrics)) {
                snap.metrics[tf] = normalizeDelta(val)
              }
            }

            // Órdenes y liquidaciones recientes
            if (data.recent_orders) {
              snap.aggressiveOrders = data.recent_orders.map(normalizeTrade)
            }
            if (data.recent_liqs) {
              snap.liquidations = data.recent_liqs.map(normalizeLiquidation)
            }
            if (data.liquidation_summary) {
              snap.liquidationSummary = data.liquidation_summary
            }
            if (data.liquidation_summaries) {
              snap.liquidationSummaries = data.liquidation_summaries
            }

            // Motor de señales
            if (data.signal_engine) {
              snap.signalEngine = data.signal_engine
            }

            // Indicators módulo 3.0 + 3.1 + 3.2
            if (data.indicators) {
              const ind = data.indicators
              if (ind.general || ind.orderflow || ind.depth) {
                snap.indicators = ind  // already nested
              } else {
                snap.indicators = { general: ind, orderflow: {}, depth: {} }  // wrap in general
              }
            }

            console.log('[WS] Snapshot indicators keys:', 
              data.indicators ? Object.keys(data.indicators) : 'NONE',
              'general keys count:', data.indicators?.general ? Object.keys(data.indicators.general).length : 0
            )
            s.loadSnapshot(snap)
            break
          }

          default:
            break
        }
      }
    } catch (err) {
      console.error('[WS] No se pudo conectar:', err)
      reconnectTimer.current = setTimeout(connect, RECONNECT_DELAY)
    }
  }

  useEffect(() => {
    connect()
    return () => {
      if (reconnectTimer.current) clearTimeout(reconnectTimer.current)
      if (wsRef.current) {
        wsRef.current.onclose = null
        wsRef.current.close()
      }
    }
  }, [])
}
