import { create } from 'zustand'

const TIMEFRAMES = ['5m', '15m', '1h', '4h', '1D']

interface Metric {
  delta: number
  delta_cumulative: number
  vwap: number
  buy_vol: number
  sell_vol: number
  period_start: number
  // Otros campos dinámicos (timeframe, etc.) según el normalizador del WS.
  [key: string]: any
}

const defaultMetric = (): Metric => ({
  delta: 0,
  delta_cumulative: 0,
  vwap: 0,
  buy_vol: 0,
  sell_vol: 0,
  period_start: 0,
})

const defaultMetrics = (): Record<string, Metric> =>
  Object.fromEntries(TIMEFRAMES.map((tf) => [tf, defaultMetric()]))

interface PriceState {
  last: number
  mark: number
  funding_rate: number
  next_funding: number
}

interface OIDivergence {
  type: string
  signal: string
  oi_change_pct: number
  price_change_pct: number
}

interface OIFlush {
  detected: boolean
  magnitude_pct: number
  direction: string | null
  window_minutes: number
}

interface OIState {
  value: number
  trend_1h: string
  trend_4h: string
  change_1h_pct: number | null
  change_4h_pct: number | null
  change_day_pct: number | null
  high_24h: number
  low_24h: number
  percentile_24h: number | null
  percentile_week: number | null
  divergence: OIDivergence
  flush: OIFlush
  timestamp: number
}

interface DOMState {
  bids: any[]
  asks: any[]
  bid_total: number
  ask_total: number
  ratio: number
  footprint?: Record<string, any>
  footprint_start?: number
}

interface IndicatorsState {
  general: Record<string, any>
  orderflow: Record<string, any>
  depth: Record<string, any>
  [key: string]: any
}

export interface IndicatorSource {
  mode: 'node' | 'legacy' | 'shadow'
  fresh: boolean
  seq: number | null
  age_ms: number | null
}

interface SignalEngineState {
  market_mode: string
  mode_since: number
  strategies_active: number
  position_open: any
  position_strategy: any
  last_evaluation_time: number
}

export interface State {
  // Precio
  price: PriceState

  // Métricas por timeframe
  metrics: Record<string, Metric>

  // Open Interest
  oi: OIState

  // DOM — raw format: {bids: [[p,q],...], asks: [[p,q],...], bid_total, ask_total, ratio}
  dom: DOMState

  // Órdenes agresivas (últimas 200 — todas >= 0.01 BTC)
  aggressiveOrders: any[]

  // Órdenes whale (últimas 100 — todas >= 1 BTC, array independiente)
  whaleOrders: any[]

  // Liquidaciones (últimas 100)
  liquidations: any[]
  liquidationSummary: any
  liquidationSummaries: Record<string, any>

  // Indicadores — nested by module
  indicators: IndicatorsState
  indicatorSource: IndicatorSource | null
  setIndicatorSource: (source: IndicatorSource | null) => void

  // Alertas P1 (máx 20)
  orderflowAlerts: any[]

  // Alertas Depth (máx 10)
  depthAlerts: any[]

  // Motor de señales
  signalEngine: SignalEngineState
  signals: any[]      // historial de señales (máx 50)
  lastSignal: any      // última señal emitida

  // Estado de conexión
  connected: boolean
  connectedAt: number
  lastHeartbeatAt: number
  lastMarketDataAt: number
  lastUpdate: number
  wsMsgCount: number

  // Paso 7 — Generator (Zustand slice para WS progress)
  generatorProgress: any
  updateGeneratorProgress: (data: any) => void

  // LLM activity (step-level granular events)
  llmActivity: any
  updateLLMActivity: (data: any) => void

  // Actions
  updatePrice: (data: any) => void
  updateMetrics: (tf: string, data: any) => void
  updateOI: (data: any) => void
  updateDOM: (data: any) => void
  addAggressiveOrdersBatch: (orders: any[]) => void
  addWhaleOrdersBatch: (orders: any[]) => void
  addLiquidation: (liq: any) => void
  addOrderflowAlert: (alert: any) => void
  addDepthAlert: (alert: any) => void
  loadModuleIndicators: (module: string, data: any) => void
  updateModuleIndicators: (module: string, data: any) => void
  updateIndicators: (data: Record<string, any>) => void
  loadIndicators: (data: Record<string, any>) => void
  updateSignalEngine: (data: any) => void
  addSignal: (signal: any) => void
  setConnected: (val: boolean) => void
  touchConnection: () => void
  touchHeartbeat: (timestamp?: number) => void
  touchMarketData: (timestamp?: number) => void
  loadSnapshot: (data: any) => void
}

const useStore = create<State>()((set) => ({
  // Precio
  price: { last: 0, mark: 0, funding_rate: 0, next_funding: 0 },

  // Métricas por timeframe
  metrics: defaultMetrics(),

  // Open Interest
  oi: {
    value: 0, trend_1h: 'flat', trend_4h: 'flat',
    change_1h_pct: null, change_4h_pct: null, change_day_pct: null,
    high_24h: 0, low_24h: 0,
    percentile_24h: null, percentile_week: null,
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

  indicatorSource: null,
  setIndicatorSource: (source) => set({ indicatorSource: source }),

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
  wsMsgCount: 0,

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

  touchConnection: () => set((state) => ({ lastUpdate: Date.now(), wsMsgCount: state.wsMsgCount + 1 })),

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
    const update: Record<string, any> = { connected: true, lastUpdate: now }
    let hasMarketData = false
    update.indicatorSource = data.indicatorSource ?? null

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
      update.whaleOrders = data.aggressiveOrders.filter((o: any) => o.quantity >= 1.0).slice(0, 100)
    }
    if (data.aggressiveOrders && data.aggressiveOrders.length > 0) hasMarketData = true
    if (data.liquidations)
      update.liquidations = data.liquidations.slice(0, 100)
    if (data.liquidations && data.liquidations.length > 0) hasMarketData = true
    if (data.liquidationSummary) update.liquidationSummary = data.liquidationSummary
    if (data.liquidationSummaries) update.liquidationSummaries = data.liquidationSummaries

    if (data.indicators) {
      const snap = data.indicators
      const merged: Record<string, any> = { general: {}, orderflow: {}, depth: {} }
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
          update.metrics[tf] = { ...update.metrics[tf], ...(val as object) }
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
  ;(window as any).store = useStore
}

export default useStore
