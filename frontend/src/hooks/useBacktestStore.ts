/**
 * useBacktestStore — Zustand store para el Backtester con job_id y WebSocket progress
 *
 * Provee:
 *   - Estado: jobId, status, progress, message, result, error, config
 *   - Acciones: startBacktest, cancelBacktest, syncProgress, loadStatus, reset
 *
 * El progreso llega vía useWebSocket.js → useBacktestStore (syncProgress).
 * Modelado igual que useGeneratorStore para consistencia.
 */

import { create } from 'zustand'

const API = '/api/backtest'

export type BacktestStatus = 'idle' | 'running' | 'completed' | 'error' | 'cancelled'

export interface BacktestConfig {
  strategy_name?: string
  date_from?: string
  date_to?: string
  mode?: string
  initial_capital?: number
  leverage?: number
  slippage_pct?: number
  symbol?: string
  data_dir?: string
  save_to_db?: boolean
  sizing_mode?: string
  fixed_usd_amount?: number
  [key: string]: any
}

export interface BacktestStoreState {
  jobId: string | null
  status: BacktestStatus
  progress: number
  message: string
  result: any
  error: string | null
  config: BacktestConfig | null

  syncProgress: (data: any) => void
  startBacktest: (config: BacktestConfig) => Promise<void>
  cancelBacktest: () => Promise<void>
  loadStatus: () => Promise<void>
  reset: () => void
}

export const useBacktestStore = create<BacktestStoreState>((set, get) => ({
  // ── Estado del job ─────────────────────────────────────────────────────────
  jobId: null,
  status: 'idle',       // 'idle' | 'running' | 'completed' | 'error' | 'cancelled'
  progress: 0,          // 0-100
  message: '',          // mensaje de progreso
  result: null,         // resultado completo del backtest
  error: null,          // mensaje de error si falló
  config: null,         // config usada para el backtest

  // ── Sync desde WebSocket ────────────────────────────────────────────────────

  syncProgress: (data) => {
    const updates: Partial<BacktestStoreState> = {}

    if (data.job_id !== undefined) updates.jobId = data.job_id
    if (data.status !== undefined) updates.status = data.status
    if (data.progress !== undefined) updates.progress = data.progress
    if (data.message !== undefined) updates.message = data.message

    if (data.status === 'completed' && data.result) {
      updates.result = data.result
      updates.progress = 100
    }

    if (data.status === 'error') {
      updates.error = data.error || data.message || 'Error desconocido'
    }

    if (data.status === 'cancelled') {
      updates.status = 'cancelled'
    }

    set(updates)
  },

  // ── API calls ────────────────────────────────────────────────────────────────

  startBacktest: async (config) => {
    // config = { strategy_name, date_from, date_to, mode, initial_capital, leverage, ... }
    set({
      status: 'running',
      progress: 0,
      message: 'Iniciando backtest...',
      result: null,
      error: null,
      config: config,
    })

    try {
      // Construir query params
      const params = new URLSearchParams({
        strategy_name: config.strategy_name || 'all',
        date_from: config.date_from || '',
        date_to: config.date_to || '',
        mode: config.mode || 'fast',
        initial_capital: String(config.initial_capital || 500),
        leverage: String(config.leverage || 5),
        slippage_pct: String(config.slippage_pct || 0.01),
        symbol: config.symbol || 'btcusdt',
        data_dir: config.data_dir || 'data',
        save_to_db: String(config.save_to_db !== false),
        sizing_mode: config.sizing_mode || 'strategy',
        fixed_usd_amount: String(config.fixed_usd_amount || 100.0),
      })

      const res = await fetch(`${API}/run?${params}`, { method: 'POST' })
      const data = await res.json()

      if (!res.ok) {
        throw new Error(data.detail || `HTTP ${res.status}`)
      }

      set({ jobId: data.job_id, status: 'running' })

    } catch (err: any) {
      set({ status: 'error', error: err.message })
    }
  },

  cancelBacktest: async () => {
    const { jobId } = get()
    if (!jobId) return

    try {
      await fetch(`${API}/cancel`, { method: 'POST' })
      set({ status: 'cancelled', message: 'Cancelado por el usuario' })
    } catch (err) {
      console.error('[BacktestStore] Error al cancelar:', err)
    }
  },

  loadStatus: async () => {
    try {
      const res = await fetch(`${API}/status`)
      if (!res.ok) return

      const data = await res.json()

      if (data.status === 'idle' || !data.status) {
        // No hay job activo
        set({
          jobId: null,
          status: 'idle',
          progress: 0,
          message: '',
          result: null,
          error: null,
        })
        return
      }

      // Hay un job - restaurar estado
      set({
        jobId: data.job_id,
        status: data.status,
        progress: data.progress || 0,
        message: data.message || '',
        result: data.result || null,
        error: data.error || null,
      })

    } catch (err) {
      console.error('[BacktestStore] Error cargando status:', err)
    }
  },

  reset: () => {
    set({
      jobId: null,
      status: 'idle',
      progress: 0,
      message: '',
      result: null,
      error: null,
      config: null,
    })
  },
}))

export default useBacktestStore
