import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it } from 'vitest'
import LLMReasoningPanel from './LLMReasoningPanel'

const historical = {
  strategy_name: 'Alpha',
  iteration: 3,
  direction: 'LONG',
  net_profit: 12.5,
  profit_factor: 1.4,
  win_rate: 48,
  max_drawdown_pct: 6,
  total_trades: 4,
  avg_trade_pnl: -1.2,
  ret_dd_ratio: 0.4,
  stagnation_pct: 12,
  payout_ratio: 1.1,
  avg_duration_minutes: 18,
  max_consecutive_losses: 2,
  fitness_score: 0.42,
  llm_reasoning: 'because flow',
  yaml_content: 'name: Alpha',
  equity_curve_json: [],
  exit_reasons_json: {},
}

const ENGLISH = [
  'Net Profit', 'Profit Factor', 'Win Rate', 'Max Drawdown', 'Avg Trade', 'Ret / DD',
  'Stagnation', 'Payout Ratio', 'Avg Duration', 'Max Consec Loss', 'Fitness Score',
  'Equity Curve', 'Exit Reasons', 'Reasoning',
]

it('translates historical financial headings without inventing Cribado disclosure', () => {
  render(<LLMReasoningPanel iteration={historical} />)
  expect(screen.getByRole('region', { name: 'Métricas' })).toHaveTextContent('Beneficio neto')
  expect(screen.getByText('Duración media')).toBeInTheDocument()
  expect(screen.getByRole('region', { name: 'Curva de equity' })).toHaveTextContent('Sin datos de curva de equity')
  expect(screen.getByRole('region', { name: 'Motivos de salida' })).toHaveTextContent('Sin datos de motivos de salida')
  expect(screen.getByRole('button', { name: 'Razonamiento' })).toBeInTheDocument()
  for (const label of ENGLISH) expect(screen.queryByText(label)).not.toBeInTheDocument()
  expect(screen.queryByText('aprox. (Cribado)')).not.toBeInTheDocument()
  expect(screen.queryByText('Cribado (aproximado)')).not.toBeInTheDocument()
  expect(screen.getByRole('region', { name: 'Métricas' })).toHaveTextContent('$12,50')
  expect(screen.getByText('18 min')).toBeInTheDocument()
})

it('keeps approximate disclosure on each screening section without a duplicated Cribado title', () => {
  render(<LLMReasoningPanel screeningDetail iteration={historical} />)
  const metrics = screen.getByRole('region', { name: 'Métricas' })
  const curve = screen.getByRole('region', { name: 'Curva de equity' })
  const exits = screen.getByRole('region', { name: 'Motivos de salida' })
  expect(metrics).toHaveTextContent('aprox. (Cribado)')
  expect(metrics).toHaveTextContent('no constituyen aprobación financiera')
  expect(metrics).not.toHaveTextContent('Cribado (aproximado)')
  expect(curve).toHaveTextContent('aprox. (Cribado)')
  expect(curve).toHaveTextContent('Sin datos de curva de equity')
  expect(exits).toHaveTextContent('aprox. (Cribado)')
  expect(exits).toHaveTextContent('Sin datos de motivos de salida')
  expect(screen.queryByRole('region', { name: 'Cribado (aproximado)' })).not.toBeInTheDocument()
  expect(screen.queryByText('Equity Curve')).not.toBeInTheDocument()
  expect(screen.queryByText('Exit Reasons')).not.toBeInTheDocument()
})

it('keeps metric and empty captions at readable size and contrast', () => {
  render(<LLMReasoningPanel iteration={historical} />)
  expect(screen.getByText('Beneficio neto')).toHaveStyle({ fontSize: '12px', color: 'rgb(196, 204, 228)' })
  expect(screen.getByText('Curva de equity')).toHaveStyle({ fontSize: '12px', color: 'rgb(196, 204, 228)' })
  expect(screen.getByText('Sin datos de curva de equity')).toHaveStyle({ fontSize: '12px', color: 'rgb(196, 204, 228)' })
  expect(screen.getByText('Sin datos de motivos de salida')).toHaveStyle({ fontSize: '12px', color: 'rgb(196, 204, 228)' })
})
