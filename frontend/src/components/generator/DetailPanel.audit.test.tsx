import { expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import DetailPanel from './DetailPanel'

const screening = {
  id: 7,
  strategy_name: 'Alpha',
  direction: 'LONG',
  timeframe: '5m',
  result_class: 'SCREENING',
  net_profit: 12.5,
  profit_factor: 1.4,
  win_rate: 48,
  max_drawdown_pct: 6,
  total_trades: 4,
  fitness_json: {
    avg_duration_minutes: 18,
    avg_trade_pnl: -1.2,
    exit_reasons_summary: {},
  },
  equity_curve_json: [],
  yaml_content: 'name: Alpha',
}

it('translates legacy financial headings and drops repeated Cribado titles without dropping approximate labels', () => {
  render(<DetailPanel strategy={screening} onClose={vi.fn()} />)
  expect(screen.getByRole('region', { name: 'Métricas' })).toHaveTextContent('aprox. (Cribado)')
  expect(screen.getByRole('region', { name: 'Métricas' })).toHaveTextContent('no constituyen aprobación financiera')
  expect(screen.getByRole('region', { name: 'Métricas' })).not.toHaveTextContent('Cribado (aproximado)')
  expect(screen.getByText('Beneficio neto')).toBeInTheDocument()
  expect(screen.getByText('Duración media')).toBeInTheDocument()
  expect(screen.getByText('Factor de beneficio')).toBeInTheDocument()
  expect(screen.getByText('Aciertos (%)')).toBeInTheDocument()
  expect(screen.getByText('Drawdown máximo')).toBeInTheDocument()
  expect(screen.queryByText('Net Profit')).not.toBeInTheDocument()
  expect(screen.queryByText('Avg Duration')).not.toBeInTheDocument()
  expect(screen.queryByText('Equity Curve')).not.toBeInTheDocument()
  expect(screen.queryByText('Exit Reasons')).not.toBeInTheDocument()
  expect(screen.queryByText(/APPROXIMATE/)).not.toBeInTheDocument()
  const curve = screen.getByRole('region', { name: 'Curva de equity' })
  const exits = screen.getByRole('region', { name: 'Motivos de salida' })
  expect(curve).toHaveTextContent('aprox. (Cribado)')
  expect(curve).toHaveTextContent('Sin datos de curva de equity')
  expect(exits).toHaveTextContent('aprox. (Cribado)')
  expect(exits).toHaveTextContent('Sin datos de motivos de salida')
  expect(screen.getByRole('region', { name: 'Operaciones' })).toHaveTextContent('aprox. (Cribado)')
  for (const name of ['Copiar', 'Descargar YAML', 'Save en Prod', 'Cerrar', 'Ver operaciones', '← Volver a resultados']) {
    expect(screen.getByRole('button', { name, exact: true })).toBeInTheDocument()
  }
})

it('keeps metric labels at readable size and contrast', () => {
  render(<DetailPanel strategy={screening} onClose={vi.fn()} />)
  const label = screen.getByText('Beneficio neto')
  expect(label).toHaveStyle({ fontSize: '12px', color: 'rgb(196, 204, 228)' })
  expect(screen.getByText('Sin datos de curva de equity').closest('div')).toHaveStyle({ fontSize: '12px', color: 'rgb(196, 204, 228)' })
})

it('translates the liquidation banner and does not mark a non-screening result as Cribado', () => {
  render(<DetailPanel strategy={{ ...screening, result_class: 'VALIDATED', liquidated: true, equity_curve_json: [], fitness_json: {} }} onClose={vi.fn()} />)
  expect(screen.getByText(/La cuenta fue liquidada/)).toBeInTheDocument()
  expect(screen.queryByText(/LIQUIDATED/)).not.toBeInTheDocument()
  expect(screen.queryByText('aprox. (Cribado)')).not.toBeInTheDocument()
  expect(screen.queryByText('Cribado aprox.')).not.toBeInTheDocument()
  expect(screen.getByRole('region', { name: 'Curva de equity' })).toHaveTextContent('Sin datos de curva de equity')
  expect(screen.getByRole('region', { name: 'Curva de equity' })).not.toHaveTextContent('aprox. (Cribado)')
})
