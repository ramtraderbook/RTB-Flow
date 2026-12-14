/**
 * gateLabels.ts — Spanish display labels for `gate_id` (falls back to the
 * raw `gate_id` if a new one is added server-side before this map catches
 * up — never hides an unknown stage).
 */
export const GATE_LABELS: Record<string, string> = {
  optimization: 'Optimización',
  static_validation: 'Validación estática',
  smoke: 'Smoke',
  semantic_verification: 'Verificación semántica',
  cribado: 'Cribado',
  replay: 'Replay Nautilus',
  wfo: 'WFO',
  true_wfo: 'True WFO',
  sensitivity: 'Sensibilidad',
  monte_carlo: 'Monte Carlo',
  scenarios: 'Escenarios',
  latency: 'Latencia',
  oos: 'Out-of-sample',
  approved_for_paper: 'Aprobado para paper',
  paper: 'Paper',
  testnet: 'Testnet',
  approved_for_real: 'Aprobado para real',
}

export function gateLabel(gateId: string): string {
  return GATE_LABELS[gateId] || gateId
}
