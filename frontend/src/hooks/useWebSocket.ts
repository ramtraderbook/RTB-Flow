import { useEffect, useRef } from 'react'
import useStore from './useStore'
import usePassiveLevelsStore from '../stores/passiveLevelsStore'
import { WS_BASE } from '../config/endpoints'
import { getAppProfile } from '../config/appProfile'

/* eslint-disable react-hooks/exhaustive-deps */

// Monotonically increasing id stamped onto every normalized trade/liquidation at ingestion.
// Never resets across re-renders; survives across WebSocket reconnects within the same page load.
let _itemSeq = 0

const WS_PATH = '/api/ws'
const RECONNECT_DELAY = 3000
const CONNECT_TIMEOUT = 10000
const HEARTBEAT_INTERVAL = 5000
const DEAD_SOCKET_TIMEOUT = 180000
const WATCHDOG_INTERVAL = 5000
const INDICATOR_FLUSH_INTERVAL = 150

// ── Normalización backend → store ────────────────────────────────────────────
// El backend usa nombres distintos a los del store. Mapeamos aquí.

function normalizePrice(d: any) {
  return {
    last: d.price ?? 0,
    mark: d.mark_price ?? 0,
    funding_rate: d.funding_rate ?? 0,
    next_funding: d.next_funding_time ?? 0,
  }
}

function normalizeDelta(d: any) {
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

function normalizeOI(d: any) {
  return {
    value: d.oi_current ?? d.oi ?? 0,
    trend_1h: d.oi_trend_1h ?? 'flat',
    trend_4h: d.oi_trend_4h ?? 'flat',
    change_1h_pct: d.oi_change_1h_pct ?? null,
    change_4h_pct: d.oi_change_4h_pct ?? null,
    change_day_pct: d.oi_change_day_pct ?? null,
    high_24h: d.oi_high_24h ?? 0,
    low_24h: d.oi_low_24h ?? 0,
    percentile_24h: d.oi_percentile_24h ?? null,
    percentile_week: d.oi_percentile_week ?? null,
    divergence: d.oi_divergence ?? { type: 'NEUTRAL', signal: 'NEUTRAL', oi_change_pct: 0, price_change_pct: 0 },
    flush: d.oi_flush ?? { detected: false, magnitude_pct: 0, direction: null, window_minutes: 0 },
    timestamp: d.timestamp ?? 0,
  }
}

function normalizeTrade(d: any) {
  return {
    _seq: ++_itemSeq,
    price: d.price ?? 0,
    quantity: d.qty ?? d.quantity ?? 0,
    side: d.side ?? '',
    type: d.category ?? d.type ?? '',
    timestamp: d.ts ?? d.timestamp ?? Date.now(),
  }
}

function normalizeLiquidation(d: any) {
  return {
    _seq: ++_itemSeq,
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

function normalizeWsUrl(rawUrl: unknown): string | null {
  if (!rawUrl || typeof rawUrl !== 'string') return null

  const trimmed = rawUrl.trim()
  if (!trimmed) return null

  try {
    if (trimmed.startsWith('/')) {
      if (typeof window === 'undefined') return null
      const base = new URL(window.location.origin)
      base.protocol = base.protocol === 'https:' ? 'wss:' : 'ws:'
      base.pathname = trimmed
      base.search = ''
      base.hash = ''
      return base.toString()
    }

    if (/^https?:\/\//i.test(trimmed)) {
      const url = new URL(trimmed)
      url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
      return url.toString()
    }

    if (!/^wss?:\/\//i.test(trimmed)) {
      return new URL(`ws://${trimmed}`).toString()
    }

    return new URL(trimmed).toString()
  } catch {
    return null
  }
}

function buildWsCandidates(): string[] {
  const candidates: (string | null)[] = []
  const envUrl = normalizeWsUrl(import.meta.env.VITE_WS_URL)
  if (envUrl) candidates.push(envUrl)

  if (typeof window !== 'undefined') {
    const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const currentPort = window.location.port

    if (currentPort !== '8000') {
      // Alineado con WS_BASE (config/endpoints.js): respeta wss:// en https y
      // permite override por VITE_WS_URL (túnel, LAN fija, deploy en otro puerto).
      candidates.push(`${WS_BASE}${WS_PATH}`)
    }

    candidates.push(`${protocol}//localhost:8000${WS_PATH}`)
    candidates.push(`${protocol}//127.0.0.1:8000${WS_PATH}`)

    // Same-origin proxy de Vite queda como fallback final.
    if (currentPort === '5173' || currentPort === '4173') {
      candidates.push(`${protocol}//${window.location.host}${WS_PATH}`)
    }

    candidates.push(`${protocol}//${window.location.host}${WS_PATH}`)
  } else {
    candidates.push('ws://localhost:8000/api/ws')
    candidates.push('ws://127.0.0.1:8000/api/ws')
  }

  return [...new Set(candidates.filter(Boolean))] as string[]
}

// ── Hook ─────────────────────────────────────────────────────────────────────

export default function useWebSocket() {
  const wsRef = useRef<WebSocket | null>(null)
  const wsCandidatesRef = useRef<string[]>(buildWsCandidates())
  const reconnectTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const connectTimeoutTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const heartbeatTimer = useRef<ReturnType<typeof setInterval> | null>(null)
  const watchdogTimer = useRef<ReturnType<typeof setInterval> | null>(null)
  const tradeBufferRef = useRef<any[]>([])
  const tradeFlushTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const indicatorBufferRef = useRef<Record<string, any> | null>(null)
  const indicatorFlushTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const socketIdRef = useRef(0)
  const activeCandidateIndexRef = useRef(0)
  const shouldReconnectRef = useRef(true)

  const clearReconnectTimer = () => {
    if (reconnectTimer.current) {
      clearTimeout(reconnectTimer.current)
      reconnectTimer.current = null
    }
  }

  const clearConnectTimeout = () => {
    if (connectTimeoutTimer.current) {
      clearTimeout(connectTimeoutTimer.current)
      connectTimeoutTimer.current = null
    }
  }

  const clearHeartbeatTimer = () => {
    if (heartbeatTimer.current) {
      clearInterval(heartbeatTimer.current)
      heartbeatTimer.current = null
    }
  }

  const clearTradeFlushTimer = () => {
    if (tradeFlushTimerRef.current) {
      clearTimeout(tradeFlushTimerRef.current)
      tradeFlushTimerRef.current = null
    }
  }

  const clearIndicatorFlushTimer = () => {
    if (indicatorFlushTimerRef.current) {
      clearTimeout(indicatorFlushTimerRef.current)
      indicatorFlushTimerRef.current = null
    }
  }

  const flushAggressiveOrdersBuffer = () => {
    clearTradeFlushTimer()
    const buffered = tradeBufferRef.current
    if (!buffered.length) return
    tradeBufferRef.current = []
    const store = useStore.getState()
    store.addAggressiveOrdersBatch(buffered)
    const whales = buffered.filter((o: any) => o.quantity >= 1.0)
    if (whales.length) store.addWhaleOrdersBatch(whales)
  }

  const scheduleAggressiveOrdersFlush = () => {
    if (tradeFlushTimerRef.current) return
    tradeFlushTimerRef.current = setTimeout(() => {
      tradeFlushTimerRef.current = null
      flushAggressiveOrdersBuffer()
    }, 100)
  }

  const flushIndicatorBuffer = () => {
    clearIndicatorFlushTimer()
    const buffered = indicatorBufferRef.current
    if (!buffered) return
    indicatorBufferRef.current = null

    const s = useStore.getState()
    const { indicator_source, ...modules } = buffered
    if (indicator_source !== undefined) s.setIndicatorSource(indicator_source)
    if (modules.general || modules.orderflow || modules.depth) {
      s.loadIndicators(modules)
      return
    }

    if (modules.indicators) {
      s.loadIndicators({ general: modules.indicators })
      return
    }

    s.updateIndicators({ general: modules })
  }

  const scheduleIndicatorFlush = () => {
    if (indicatorFlushTimerRef.current) return
    indicatorFlushTimerRef.current = setTimeout(() => {
      indicatorFlushTimerRef.current = null
      flushIndicatorBuffer()
    }, INDICATOR_FLUSH_INTERVAL)
  }

  const releaseSocket = (socket: WebSocket | null, { close = false, code = 1000, reason = 'cleanup' }: { close?: boolean, code?: number, reason?: string } = {}) => {
    if (!socket) return

    socket.onclose = null
    socket.onerror = null
    socket.onopen = null
    socket.onmessage = null

    if (!close) return

    try {
      if (socket.readyState === WebSocket.CONNECTING) {
        socket.addEventListener('open', () => {
          try {
            socket.close(code, reason)
          } catch (err) {
            console.warn('[WS] No se pudo cerrar socket diferido:', err)
          }
        }, { once: true })
      } else if (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CLOSING) {
        socket.close(code, reason)
      }
    } catch (err) {
      console.warn('[WS] No se pudo cerrar socket:', err)
    }
  }

  const invalidateCurrentSocket = () => {
    socketIdRef.current += 1
    wsRef.current = null
    clearConnectTimeout()
    clearHeartbeatTimer()
    clearTradeFlushTimer()
    clearIndicatorFlushTimer()
  }

  const nextCandidateIndex = () => {
    const total = wsCandidatesRef.current.length
    if (!total) return 0
    activeCandidateIndexRef.current = (activeCandidateIndexRef.current + 1) % total
    return activeCandidateIndexRef.current
  }

  const scheduleReconnect = (reason?: string) => {
    void reason
    if (!shouldReconnectRef.current) return

    clearReconnectTimer()

    reconnectTimer.current = setTimeout(() => {
      reconnectTimer.current = null
      connect({ force: true })
    }, RECONNECT_DELAY)
  }

  const failConnection = (reason: string, socket: WebSocket | null, socketId: number, error: any = null) => {
    if (socketId !== socketIdRef.current) return

    flushAggressiveOrdersBuffer()
    flushIndicatorBuffer()

    if (error) {
      console.error(`[WS] ${reason}`, error)
    } else {
      console.warn(`[WS] ${reason}`)
    }

    invalidateCurrentSocket()
    useStore.getState().setConnected(false)

    nextCandidateIndex()

    try {
      if (socket && socket.readyState === WebSocket.OPEN) {
        socket.close(4001, reason)
      } else if (socket && socket.readyState === WebSocket.CONNECTING) {
        releaseSocket(socket, { close: true, code: 4001, reason })
      }
    } catch (err) {
      console.warn('[WS] No se pudo cerrar socket defectuoso:', err)
    }

    scheduleReconnect(reason)
  }

  const connect = ({ force = false }: { force?: boolean } = {}) => {
    if (!shouldReconnectRef.current) return

    const candidates = wsCandidatesRef.current
    if (!candidates.length) {
      console.error('[WS] No hay candidatos válidos para WebSocket')
      return
    }

    const existing = wsRef.current
    if (existing && existing.readyState !== WebSocket.CLOSED) {
      if (existing.readyState === WebSocket.OPEN && !force) return

      if (existing.readyState === WebSocket.CONNECTING && !force) return

      invalidateCurrentSocket()
      releaseSocket(existing, { close: true, reason: force ? 'superseded connection' : 'cleanup' })
    }

    clearReconnectTimer()

    try {
      const candidateIndex = activeCandidateIndexRef.current % candidates.length
      const wsUrl = candidates[candidateIndex]
      console.log(`[WS] Intentando candidato ${candidateIndex + 1}/${candidates.length}: ${wsUrl}`)
      const ws = new WebSocket(wsUrl)
      wsRef.current = ws
      const socketId = socketIdRef.current

      clearConnectTimeout()
      connectTimeoutTimer.current = setTimeout(() => {
        if (wsRef.current === ws && ws.readyState === WebSocket.CONNECTING) {
          failConnection('Timeout de conexión WebSocket', ws, socketId)
        }
      }, CONNECT_TIMEOUT)

      ws.onopen = () => {
        if (socketId !== socketIdRef.current) return

        console.log('[WS] Conectado a', wsUrl)
        clearConnectTimeout()
        useStore.getState().setConnected(true)
        usePassiveLevelsStore.getState().markStale(false)
        clearReconnectTimer()

        const sendHeartbeat = () => {
          if (socketId !== socketIdRef.current) return
          if (ws.readyState !== WebSocket.OPEN) return

          try {
            ws.send(JSON.stringify({ type: 'ping', timestamp: Date.now() }))
          } catch (err) {
            console.warn('[WS] No se pudo enviar heartbeat:', err)
          }
        }

        sendHeartbeat()
        clearHeartbeatTimer()
        heartbeatTimer.current = setInterval(sendHeartbeat, HEARTBEAT_INTERVAL)
      }

      ws.onclose = () => {
        if (socketId !== socketIdRef.current) return

        console.log('[WS] Desconectado, reconectando en 3s...')
        flushAggressiveOrdersBuffer()
        flushIndicatorBuffer()
        invalidateCurrentSocket()
        useStore.getState().setConnected(false)
        usePassiveLevelsStore.getState().markStale(true)

        if (shouldReconnectRef.current) {
          scheduleReconnect('close')
        }
      }

      ws.onerror = (event) => {
        failConnection('Error de conexión a WebSocket', ws, socketId, event)
      }

      ws.onmessage = (event) => {
        if (socketId !== socketIdRef.current) return

        let msg: any
        try {
          msg = JSON.parse(event.data)
        } catch (err) {
          console.error('[WS] JSON.parse error:', err, 'Data preview:', typeof event.data === 'string' ? event.data.substring(0, 100) : '[non-string data]')
          return
        }

        // Backend siempre envía {"type": "...", "data": {...}}
        const { type, data } = msg
        if (!type || data === undefined) return

        const s = useStore.getState()
        s.touchConnection()

        switch (type) {
          case 'pong':
            s.touchHeartbeat()
            break

          case 'price':
            s.touchMarketData()
            s.updatePrice(normalizePrice(data))
            break

          case 'delta_update': {
            s.touchMarketData()
            const nd = normalizeDelta(data)
            s.updateMetrics(nd.timeframe, nd)
            break
          }

          case 'vwap_update':
            s.touchMarketData()
            s.updateMetrics(data.timeframe, { vwap: data.vwap ?? 0 })
            break

          case 'oi_update':
            s.touchMarketData()
            s.updateOI(normalizeOI(data))
            break

          case 'dom_update':
            s.touchMarketData()
            s.updateDOM(data)
            break

          case 'trade':
            s.touchMarketData()
            tradeBufferRef.current.push(normalizeTrade(data))
            scheduleAggressiveOrdersFlush()
            break

          case 'liquidation':
            s.touchMarketData()
            s.addLiquidation(normalizeLiquidation(data))
            break

          case 'indicator_update': {
            if (!data || typeof data !== 'object') break
            // data is { general: {...}, orderflow: {...}, depth: {...} }
            // or could be just { indicators: {...} }
            // MERGE into the buffer (not replace) so multiple module payloads
            // arriving within the same 150ms flush window are all preserved.
            s.touchMarketData()
            const prev = indicatorBufferRef.current || {}
            const merged: Record<string, any> = { ...prev, indicator_source: data.indicator_source ?? null }
            for (const [k, v] of Object.entries(data)) {
              if (v && typeof v === 'object' && !Array.isArray(v)
                  && merged[k] && typeof merged[k] === 'object') {
                merged[k] = { ...merged[k], ...(v as object) }
              } else {
                merged[k] = v
              }
            }
            indicatorBufferRef.current = merged
            scheduleIndicatorFlush()
            break
          }

          case 'orderflow_absorption':
          case 'orderflow_squeeze':
          case 'orderflow_cascade':
          case 'orderflow_sweep':
            // Store as alert in the store
            s.touchMarketData()
            s.addOrderflowAlert({ type, data, timestamp: Date.now() })
            break

          case 'depth_alert':
            s.touchMarketData()
            s.addDepthAlert({ type: data.alert_type, data, timestamp: Date.now() })
            break

          case 'signal':
            s.addSignal({ ...data, timestamp: data.timestamp || Date.now() })
            break

          case 'signal_engine_status':
            s.updateSignalEngine(data)
            break

          case 'generator_progress':
            if (getAppProfile() !== 'lab') s.updateGeneratorProgress(data)
            break

          case 'llm_activity':
            s.updateLLMActivity(data)
            break

          case 'passive_levels_update':
            s.touchMarketData()
            usePassiveLevelsStore.getState().applyPassiveLevelsUpdate(data)
            break

          case 'snapshot': {
            const snap: Record<string, any> = {}
            snap.indicatorSource = data.indicator_source ?? data.indicators?.indicator_source ?? null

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
              const mapped = data.recent_orders.map(normalizeTrade)
              snap.aggressiveOrders = mapped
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

            s.loadSnapshot(snap)
            break
          }

          default:
            break
        }
      }
    } catch (err) {
      console.error('[WS] No se pudo conectar:', err)
      invalidateCurrentSocket()
      useStore.getState().setConnected(false)
      nextCandidateIndex()
      scheduleReconnect('connect-failure')
    }
  }

  useEffect(() => {
    watchdogTimer.current = setInterval(() => {
      const ws = wsRef.current
      const { connected, connectedAt, lastUpdate } = useStore.getState()

      // Recovery loop: si estamos offline y no hay reconnect pendiente,
      // reintentar activamente en vez de depender solo de onclose/onerror.
      if (!connected) {
        const isSocketInactive = !ws || ws.readyState === WebSocket.CLOSED
        if (isSocketInactive && !reconnectTimer.current) {
          connect({ force: true })
        }
        return
      }

      if (!ws || ws.readyState !== WebSocket.OPEN) return

      const activityRef = lastUpdate || connectedAt
      const inactivityAgeMs = activityRef ? Date.now() - activityRef : Number.POSITIVE_INFINITY

      // Solo forzamos reconexión si el socket lleva demasiado tiempo sin
      // cualquier actividad real. Un pong ausente por sí solo no basta.
      if (inactivityAgeMs > DEAD_SOCKET_TIMEOUT) {
        console.warn('[WS] Socket inactivo demasiado tiempo, forzando reconexión')
        try {
          ws.close(4000, 'dead socket watchdog')
        } catch (err) {
          console.warn('[WS] No se pudo cerrar WS por watchdog:', err)
        }
      }
    }, WATCHDOG_INTERVAL)

      return () => {
        if (watchdogTimer.current) clearInterval(watchdogTimer.current)
      }
    }, [])

  useEffect(() => {
    connect()
    return () => {
      shouldReconnectRef.current = false
      clearReconnectTimer()
      clearConnectTimeout()
      clearHeartbeatTimer()
      flushAggressiveOrdersBuffer()
      flushIndicatorBuffer()
      clearTradeFlushTimer()
      clearIndicatorFlushTimer()
      if (watchdogTimer.current) clearInterval(watchdogTimer.current)
      releaseSocket(wsRef.current, { close: true, code: 1000, reason: 'component unmounted' })
      wsRef.current = null
    }
  }, [])
}
