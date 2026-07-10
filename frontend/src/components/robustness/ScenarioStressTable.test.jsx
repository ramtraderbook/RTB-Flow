import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import ScenarioStressTable from './ScenarioStressTable'

function scenario(overrides = {}) {
  return {
    name: 'high_fees',
    fees_multiplier: 2.0,
    slippage_multiplier: 1.0,
    baseline_metrics: {},
    stressed_metrics: {},
    degradation_pct: -0.125,
    retention_pct: 0.875,
    sign_flipped: false,
    passed: true,
    ...overrides,
  }
}

function report(overrides = {}) {
  return {
    schema_version: 'scenarios/2',
    generated_at: '2026-07-08T00:00:00Z',
    run: {},
    scenarios: [scenario()],
    passed_count: 1,
    failed_count: 0,
    promotion_gate: 'ROBUST',
    inconclusive: false,
    baseline_metrics: {},
    ...overrides,
  }
}

describe('ScenarioStressTable', () => {
  it.each(['ROBUST', 'CAUTION', 'REJECT', 'INCONCLUSIVE'])(
    'renders a %s badge verbatim from promotion_gate',
    (gate) => {
      render(<ScenarioStressTable report={report({ promotion_gate: gate })} />)
      expect(screen.getByText(gate)).toBeInTheDocument()
    }
  )

  it('INCONCLUSIVE uses the neutral gray color, not red', () => {
    render(<ScenarioStressTable report={report({ promotion_gate: 'INCONCLUSIVE' })} />)
    const badge = screen.getByText('INCONCLUSIVE')
    expect(badge).toHaveStyle({ background: '#4b5563' })
  })

  it('REJECT uses the red color', () => {
    render(<ScenarioStressTable report={report({ promotion_gate: 'REJECT' })} />)
    const badge = screen.getByText('REJECT')
    expect(badge).toHaveStyle({ background: '#dc2626' })
  })

  it('renders passed_count/failed_count summary', () => {
    render(<ScenarioStressTable report={report({ passed_count: 3, failed_count: 2 })} />)
    expect(screen.getByText('3')).toBeInTheDocument()
    expect(screen.getByText('2')).toBeInTheDocument()
  })

  it('renders one row per scenario with retention/degradation/sign_flipped/passed', () => {
    render(
      <ScenarioStressTable
        report={report({
          scenarios: [
            scenario({ name: 'high_fees', passed: true }),
            scenario({ name: 'high_slippage', passed: false, sign_flipped: true }),
          ],
        })}
      />
    )
    expect(screen.getByText('high_fees')).toBeInTheDocument()
    expect(screen.getByText('high_slippage')).toBeInTheDocument()
    expect(screen.getByText('PASA')).toBeInTheDocument()
    expect(screen.getByText('FALLA')).toBeInTheDocument()
    expect(screen.getByText('sí')).toBeInTheDocument()
  })

  it('renders retention_pct/degradation_pct as FRACTION-scale x100 (CRITICAL 100x unit fix)', () => {
    render(
      <ScenarioStressTable
        report={report({
          scenarios: [scenario({ retention_pct: 0.875, degradation_pct: -0.125 })],
        })}
      />
    )
    expect(screen.getByText('+87,50%')).toBeInTheDocument()
    expect(screen.getByText('-12,50%')).toBeInTheDocument()
  })

  it('renders an interpretation line for the gate', () => {
    render(<ScenarioStressTable report={report({ promotion_gate: 'CAUTION' })} />)
    expect(screen.getByText(/retención degradada/)).toBeInTheDocument()
  })

  it('is advisory-only: no button, no disabled control, no promotion side effect exists in the DOM', () => {
    const { container } = render(<ScenarioStressTable report={report({ promotion_gate: 'REJECT' })} />)
    expect(container.querySelectorAll('button')).toHaveLength(0)
    expect(container.querySelectorAll('[disabled]')).toHaveLength(0)
    expect(screen.getByText(/no bloquea ni habilita/)).toBeInTheDocument()
  })

  it('null metrics render "—", never the literal null/undefined', () => {
    const { container } = render(
      <ScenarioStressTable
        report={report({
          scenarios: [scenario({ retention_pct: null, degradation_pct: null, sign_flipped: null, passed: null })],
        })}
      />
    )
    expect(container.textContent).not.toMatch(/null|undefined/i)
  })

  it('missing report renders empty-state, no crash', () => {
    render(<ScenarioStressTable report={null} />)
    expect(screen.getByText(/No hay reporte de escenarios/)).toBeInTheDocument()
  })

  it('empty scenarios array renders "No scenarios" without crashing', () => {
    render(<ScenarioStressTable report={report({ scenarios: [] })} />)
    expect(screen.getByText(/No hay escenarios en este reporte/)).toBeInTheDocument()
  })
})
