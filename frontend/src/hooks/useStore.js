import { create } from 'zustand'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

const defaultMetric = () => ({
  delta: 0,
  delta_cumulative: 0,
  vwap: 0,
  buy_vol: 0,
  sell_vol: 0,
  period_start: 0,
})

const defaultMetrics = () =>
  Object.fromEntries(TIMEFRAMES.map((tf) => [tf, defaultMetric()]))

const useStore = create((set) => ({
  // Precio
  price: { last: 0, mark: 0, funding_rate: 0, next_funding: 0 },

  // Métricas por timeframe
  metrics: defaultMetrics(),

  // Open Interest
  oi: {
    value: 0, trend_1h: 'flat', trend_4h: 'flat',
    change_1h_pct: null, change_4h_pct: null, change_day_pct: null,
    high_24h: 0, low_24h: 0,
    percentile_24h: 50, percentile_week: null,
    divergence: { type: 'NEUTRAL', signal: 'NEUTRAL', oi_change_pct: 0, price_change_pct: 0 },
    flush: { detected: false, magnitude_pct: 0, direction: null, window_minutes: 0 },
    timestamp: 0,
  },

  // DOM — raw format: {bids: [[p,q],...], asks: [[p,q],...], bid_total, ask_total, ratio}
  dom: { bids: [], asks: [], bid_total: 0, ask_total: 0, ratio: 0 },

  // Órdenes agresivas (últimas 200 — todas >= 0.01 BTC)
  aggressiveOrders: [],

  // Órdenes whale (últimas 100 — todas >= 1 BTC, array independiente)
  whaleOrders: [],

  // Liquidaciones (últimas 100)
  liquidations: [],
  liquidationSummary: null,
  liquidationSummaries: {},

  // Indicadores — nested by module
  indicators: {
    general: {},
    orderflow: {},
    depth: {},
  },

  // Alertas P1 (máx 20)
  orderflowAlerts: [],

  // Alertas Depth (máx 10)
  depthAlerts: [],

  // Motor de señales
  signalEngine: {
    market_mode: 'RANGE',
    mode_since: 0,
    strategies_active: 0,
    position_open: null,
    position_strategy: null,
    last_evaluation_time: 0,
  },
  signals: [],      // historial de señales (máx 50)
  lastSignal: null, // última señal emitida

  // Estado de conexión
  connected: false,
  connectedAt: 0,
  lastHeartbeatAt: 0,
  lastMarketDataAt: 0,
  lastUpdate: 0,

  // Actions
  updatePrice: (data) => set({ price: data }),

  updateMetrics: (tf, data) =>
    set((state) => ({
      metrics: {
        ...state.metrics,
        [tf]: { ...state.metrics[tf], ...data },
      },
    })),

  updateOI: (data) => set({ oi: data }),

  updateDOM: (data) => set({ dom: data }),

  addAggressiveOrder: (order) =>
    set((state) => ({
      aggressiveOrders: [order, ...state.aggressiveOrders].slice(0, 200),
    })),

  addAggressiveOrdersBatch: (orders) => {
    if (!Array.isArray(orders) || !orders.length) return
    set((state) => ({
      aggressiveOrders: [...orders.slice().reverse(), ...state.aggressiveOrders].slice(0, 200),
    }))
  },

  addWhaleOrdersBatch: (orders) => {
    if (!Array.isArray(orders) || !orders.length) return
    set((state) => ({
      whaleOrders: [...orders.slice().reverse(), ...state.whaleOrders].slice(0, 100),
    }))
  },

  addLiquidation: (liq) =>
    set((state) => ({
      liquidations: [liq, ...state.liquidations].slice(0, 100),
    })),

  addOrderflowAlert: (alert) =>
    set((state) => ({
      orderflowAlerts: [alert, ...state.orderflowAlerts].slice(0, 20),
    })),

  addDepthAlert: (alert) =>
    set((state) => ({
      depthAlerts: [alert, ...state.depthAlerts].slice(0, 10),
    })),

  // Replace entire module's indicators
  loadModuleIndicators: (module, data) =>
    set((state) => ({
      indicators: { ...state.indicators, [module]: data },
    })),

  // Merge partial indicators for a module
  updateModuleIndicators: (module, data) =>
    set((state) => ({
      indicators: {
        ...state.indicators,
        [module]: { ...state.indicators[module], ...data },
      },
    })),

  // Deep merge by module name — backward compat
  updateIndicators: (data) =>
    set((state) => {
      const newIndicators = { ...state.indicators }
      for (const [module, vals] of Object.entries(data)) {
        if (typeof vals === 'object' && vals !== null && !Array.isArray(vals)) {
          newIndicators[module] = { ...(newIndicators[module] || {}), ...vals }
        }
      }
      return { indicators: newIndicators }
    }),

  // Replace module indicators — backward compat
  loadIndicators: (data) =>
    set((state) => {
      const newIndicators = { ...state.indicators }
      for (const [module, vals] of Object.entries(data)) {
        if (typeof vals === 'object' && vals !== null && !Array.isArray(vals)) {
          // Only update if incoming data has content; merge to avoid losing existing data
          if (Object.keys(vals).length > 0) {
            newIndicators[module] = { ...(newIndicators[module] || {}), ...vals }
          }
        }
      }
      return { indicators: newIndicators }
    }),

  updateSignalEngine: (data) => set({ signalEngine: data }),

  addSignal: (signal) =>
    set((state) => ({
      signals: [signal, ...state.signals].slice(0, 50),
      lastSignal: signal,
    })),

  setConnected: (val) =>
    set((state) => ({
      connected: val,
      connectedAt: val ? Date.now() : state.connectedAt,
      lastHeartbeatAt: val ? 0 : state.lastHeartbeatAt,
      lastMarketDataAt: val ? 0 : state.lastMarketDataAt,
      lastUpdate: val ? Date.now() : state.lastUpdate,
    })),

  touchConnection: () => set({ lastUpdate: Date.now() }),

  touchHeartbeat: (timestamp = Date.now()) =>
    set({ lastHeartbeatAt: timestamp, lastUpdate: Date.now() }),

  touchMarketData: (timestamp = Date.now()) =>
    set({ lastMarketDataAt: timestamp, lastUpdate: Date.now() }),

  // Paso 7 — Generator (Zustand slice para WS progress)
  generatorProgress: null,
  updateGeneratorProgress: (data) => set({ generatorProgress: data }),

  // LLM activity (step-level granular events)
  llmActivity: null,
  updateLLMActivity: (data) => set({ llmActivity: data }),

  // loadSnapshot recibe datos ya normalizados desde useWebSocket.js
  loadSnapshot: (data) => {
    const now = Date.now()
    const update = { connected: true, lastUpdate: now }
    let hasMarketData = false

    if (data.price) {
      update.price = data.price
      hasMarketData = true
    }
    if (data.oi) {
      update.oi = data.oi
      hasMarketData = true
    }
    if (data.dom) {
      update.dom = data.dom
      hasMarketData = true
    }
    if (data.aggressiveOrders) {
      update.aggressiveOrders = data.aggressiveOrders.slice(0, 200)
      update.whaleOrders = data.aggressiveOrders.filter((o) => o.quantity >= 1.0).slice(0, 100)
    }
    if (data.aggressiveOrders && data.aggressiveOrders.length > 0) hasMarketData = true
    if (data.liquidations)
      update.liquidations = data.liquidations.slice(0, 100)
    if (data.liquidations && data.liquidations.length > 0) hasMarketData = true
    if (data.liquidationSummary) update.liquidationSummary = data.liquidationSummary
    if (data.liquidationSummaries) update.liquidationSummaries = data.liquidationSummaries

    if (data.indicators) {
      const snap = data.indicators
      const merged = { general: {}, orderflow: {}, depth: {} }
      if (snap.general && Object.keys(snap.general).length > 0) {
        merged.general = snap.general
        hasMarketData = true
      }
      if (snap.orderflow && Object.keys(snap.orderflow).length > 0) {
        merged.orderflow = snap.orderflow
        hasMarketData = true
      }
      if (snap.depth && Object.keys(snap.depth).length > 0) {
        merged.depth = snap.depth
        hasMarketData = true
      }
      // Only set indicators if we have actual data
      if (Object.keys(merged.general).length > 0 || Object.keys(merged.orderflow).length > 0 || Object.keys(merged.depth).length > 0) {
        update.indicators = merged
      }
    }

    if (data.metrics) {
      update.metrics = defaultMetrics()
      for (const [tf, val] of Object.entries(data.metrics)) {
        if (update.metrics[tf] !== undefined) {
          update.metrics[tf] = { ...update.metrics[tf], ...val }
          hasMarketData = true
        }
      }
    }

    if (data.signalEngine) update.signalEngine = data.signalEngine

    if (hasMarketData) update.lastMarketDataAt = now

    set(update)
  },
}))

// Exponer store globalmente para debugging en desarrollo
if (typeof window !== 'undefined' && import.meta.env.DEV) {
  window.store = useStore
}

export default useStore
