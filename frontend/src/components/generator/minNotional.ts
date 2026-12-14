// Keep aligned with the minimum in backend_nautilus/backtest/simulator.py.
export const MIN_NOTIONAL_USDT = 100

export function baseNotional(config: any): number | null {
  const { initial_capital: capital, leverage, combinator: c } = config
  // AUTO uses BacktestConfig's 100% max-position cap for both sizing modes.
  const amount = c.sizing_mode === 'fixed_usd' ? Math.min(c.fixed_usd_amount, capital) : capital * Math.min(c.base_pct, 100) / 100
  const value = amount * leverage
  return Number.isFinite(value) ? value : null
}

export function rejectionCount(strategy: any): number | null {
  let fitness = strategy?.fitness_json
  if (typeof fitness === 'string') { try { fitness = JSON.parse(fitness) } catch { fitness = null } }
  const evidence = strategy?.min_notional_rejections ?? fitness?.min_notional_rejections ?? fitness?.screening_evidence?.min_notional_rejections ?? strategy?.screening_evidence?.min_notional_rejections
  return Number.isInteger(evidence?.count) && evidence.count >= 0 ? evidence.count : null
}

export function totalRejections(rows: any[]): number | null {
  const counts = rows.map(rejectionCount).filter((count): count is number => count != null)
  const total = counts.reduce((a, b) => a + b, 0)
  return total > 0 ? total : null
}
