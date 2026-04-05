/**
 * useGenerator — Zustand store + hook para el Generador de Estrategias (Paso 7)
 *
 * Provee:
 *   - Estado: status, progress, results, runHistory, config, loading, toast, sort, expanded
 *   - Acciones: startRun, runManual, stopRun, loadRun, loadHistory, deleteRun, saveStrategy, downloadYaml
 *
 * El WS sync llega vía useWebSocket.js → useStore.js (generatorProgress).
 * Este hook se suscribe a ese campo y reacciona en useEffect del componente.
 */

import { create } from 'zustand'

const API = '/api/generator'

// ── Config por defecto ────────────────────────────────────────────────────────

export const DEFAULT_CONFIG = {
  mode: 'auto',
  manual_yaml: '',
  combinator: {
    modules: ['orderflow'],
    num_indicators: [2, 3],
    direction: 'LONG',
    timeframes: ['5m', '15m'],
    allowed_market_modes: ['TRENDING_BULLISH', 'RANGE'],
    backtest_mode: 'precise',
    sl_range: [0.3, 0.8],
    sl_step: 0.1,
    tp_type: 'rr_ratio',
    tp1_range: [1.0, 2.0],
    tp2_range: [2.0, 3.5],
    max_hold_range: [1200, 3600],
    trailing_enabled: true,
    trailing_type: 'structure',
    max_strategies: 50,
    // Position Sizing
    sizing_mode: 'convergence',       // 'convergence' | 'fixed_usd'
    base_pct: 5.0,
    per_extra_optional: 2.0,
    max_pct: 10.0,
    fixed_usd_amount: 100.0,
  },
  date_from: '2026-01-01',
  date_to: '2026-03-10',
  initial_capital: 500,
  leverage: 5,
  slippage_pct: 0.01,
  taker_fee: 0.00055,
  maker_fee: 0.00020,
  min_profit_factor: 1.0,
  max_drawdown_pct: 15.0,
  min_trades: 30,
  min_win_rate: 40.0,
  max_consecutive_losses: 15,
  min_avg_trade_pnl: 0.0,
  max_stagnation_pct: 30.0,
  seed: null,
  shuffle: true,
}

// ── Store ─────────────────────────────────────────────────────────────────────

export const useGeneratorStore = create((set, get) => ({
  // Estado de ejecución
  status: 'idle',          // 'idle'|'generating'|'backtesting'|'paused'|'completed'|'stopped'|'error'
  progress: null,          // GeneratorProgress dict del backend
  runId: null,

  // Resultados del run actual o seleccionado
  results: [],             // estrategias que pasaron filtros
  allResults: [],          // todas las evaluadas

  // Historial de runs
  runHistory: [],
  selectedRunId: null,

  // Config del formulario
  config: { ...DEFAULT_CONFIG },

  // UI state
  loading: false,
  error: null,
  toast: null,             // { msg, type: 'success' | 'error' | 'info' }
  sortKey: 'fitness_score',
  sortDir: 'desc',
  expandedId: null,        // strategy id expandido en la tabla
  showAllResults: false,   // mostrar todas o solo las que pasaron

  // ── Acciones UI ──────────────────────────────────────────────────────────

  setConfig: (partial) =>
    set((s) => ({ config: { ...s.config, ...partial } })),

  setCombinator: (partial) =>
    set((s) => ({
      config: { ...s.config, combinator: { ...s.config.combinator, ...partial } },
    })),

  setSort: (key) =>
    set((s) => ({
      sortDir: s.sortKey === key ? (s.sortDir === 'desc' ? 'asc' : 'desc') : 'desc',
      sortKey: key,
    })),

  setExpanded: (id) =>
    set((s) => ({ expandedId: s.expandedId === id ? null : id })),

  setShowAllResults: (v) => set({ showAllResults: v }),

  showToast: (msg, type = 'success') => {
    set({ toast: { msg, type } })
    setTimeout(() => set({ toast: null }), 4000)
  },

  clearResults: () =>
    set({ results: [], allResults: [], progress: null, status: 'idle', runId: null, expandedId: null }),

  // ── Sync con WebSocket (llamado desde useWebSocket.js vía useStore) ───────

  syncProgress: (data) => {
    set({ status: data.status, progress: data, runId: data.run_id })
    if (data.status === 'completed' || data.status === 'stopped') {
      // Cargar resultados automáticamente al terminar
      get().loadRun(data.run_id)
      get().loadHistory()
    }
  },

  // ── API calls ─────────────────────────────────────────────────────────────

  startRun: async (config) => {
    set({ loading: true, error: null, results: [], allResults: [], expandedId: null })
    try {
      const res = await fetch(`${API}/run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(config),
      })
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
      set({ runId: data.run_id, status: 'generating' })
      get().showToast(`Run iniciado: ${data.total_strategies} estrategias a testear`, 'info')
    } catch (err) {
      set({ error: err.message, status: 'error' })
      get().showToast(err.message, 'error')
    } finally {
      set({ loading: false })
    }
  },

  runManual: async (config) => {
    set({ loading: true, error: null, results: [], allResults: [], status: 'backtesting', expandedId: null })
    try {
      const res = await fetch(`${API}/run-manual`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(config),
      })
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`)
      const result = data.result ? [{ ...data.result, id: 1 }] : []
      set({
        results: result,
        allResults: result,
        status: data.status || 'completed',
        runId: data.run_id,
      })
      if (result.length > 0) {
        const pf = result[0].profit_factor?.toFixed(2) ?? '—'
        const wr = result[0].win_rate?.toFixed(1) ?? '—'
        get().showToast(`Backtest manual OK — PF ${pf} | WR ${wr}%`, 'success')
      } else {
        get().showToast('Sin trades — revisa el YAML y el rango de fechas', 'error')
      }
    } catch (err) {
      set({ error: err.message, status: 'error' })
      get().showToast(err.message, 'error')
    } finally {
      set({ loading: false })
    }
  },

  stopRun: async () => {
    const { runId } = get()
    if (!runId) return
    try {
      await fetch(`${API}/stop`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ run_id: runId }),
      })
      get().showToast('Stop solicitado — esperando que termine la estrategia actual...', 'info')
    } catch (err) {
      console.error('[Generator] Error al detener run:', err)
    }
  },

  pauseRun: async () => {
    const { runId } = get()
    if (!runId) return
    try {
      await fetch(`${API}/pause`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ run_id: runId }),
      })
      get().showToast('Pause solicitado — se pausará al terminar la estrategia actual', 'info')
    } catch (err) {
      console.error('[Generator] Error al pausar run:', err)
    }
  },

  resumeRun: async () => {
    const { runId } = get()
    if (!runId) return
    try {
      await fetch(`${API}/resume`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ run_id: runId }),
      })
      get().showToast('Reanudando generación...', 'success')
    } catch (err) {
      console.error('[Generator] Error al reanudar run:', err)
    }
  },

  loadRun: async (runId) => {
    set({ loading: true })
    try {
      const res = await fetch(`${API}/runs/${runId}/strategies?passed_only=false`)
      if (!res.ok) throw new Error('Run no encontrado')
      const strategies = await res.json()
      const passed = strategies.filter((s) => s.passes_filters === 1)
      set({ results: passed, allResults: strategies, selectedRunId: runId })
    } catch (err) {
      set({ error: err.message })
    } finally {
      set({ loading: false })
    }
  },

  loadStatus: async () => {
    // Consulta al backend si hay un run activo y restaura el estado del store.
    // Se llama al montar la página para recuperar el estado tras un reload.
    try {
      const res = await fetch(`${API}/status`)
      if (!res.ok) return
      const data = await res.json()
      const ACTIVE_STATUSES = ['running', 'backtesting', 'paused', 'generating']
      if (ACTIVE_STATUSES.includes(data.status) && data.progress) {
        const p = data.progress
        set({
          status: p.status || 'generating',
          progress: p,
          runId: p.run_id || null,
        })
      } else {
        // Backend no tiene run activo — limpiar estado completo
        set({ status: 'idle', progress: null, runId: null, results: [], allResults: [] })
      }
    } catch (err) {
      console.error('[Generator] Error al recuperar status:', err)
    }
  },

  loadHistory: async () => {
    try {
      const res = await fetch(`${API}/runs?limit=20`)
      if (!res.ok) return
      const runs = await res.json()
      set({ runHistory: runs })
    } catch (err) {
      console.error('[Generator] Error cargando historial:', err)
    }
  },

  deleteRun: async (runId) => {
    try {
      const res = await fetch(`${API}/runs/${runId}`, { method: 'DELETE' })
      if (!res.ok) {
        const d = await res.json()
        throw new Error(d.detail || 'No se pudo eliminar')
      }
      set((s) => ({
        runHistory: s.runHistory.filter((r) => r.run_id !== runId),
        ...(s.selectedRunId === runId ? { selectedRunId: null, results: [], allResults: [] } : {}),
      }))
      get().showToast('Run eliminado', 'success')
    } catch (err) {
      get().showToast(err.message, 'error')
    }
  },

  saveStrategy: async (strategyId, strategyName) => {
    try {
      const res = await fetch(`${API}/strategies/${strategyId}/save`, { method: 'POST' })
      const data = await res.json()
      if (!res.ok) throw new Error(data.detail || 'No se pudo guardar')
      get().showToast(`Guardado en produccion: ${data.path}`, 'success')
    } catch (err) {
      get().showToast(err.message, 'error')
    }
  },

  downloadYaml: async (strategyId, strategyName) => {
    try {
      const res = await fetch(`${API}/strategies/${strategyId}/yaml`)
      if (!res.ok) throw new Error('No se pudo descargar')
      const text = await res.text()
      const blob = new Blob([text], { type: 'text/yaml' })
      const url = URL.createObjectURL(blob)
      const a = document.createElement('a')
      a.href = url
      a.download = `${strategyName || `strategy_${strategyId}`}.yaml`
      document.body.appendChild(a)
      a.click()
      document.body.removeChild(a)
      URL.revokeObjectURL(url)
    } catch (err) {
      get().showToast(err.message, 'error')
    }
  },
}))

// ── Hook por defecto ──────────────────────────────────────────────────────────

export default function useGenerator() {
  return useGeneratorStore()
}
