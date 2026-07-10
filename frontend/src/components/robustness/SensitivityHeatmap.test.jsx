import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import SensitivityHeatmap from './SensitivityHeatmap'

function foldWith(params, candidateParams = [{ threshold: 0.5 }]) {
  return { fold_id: 1, params, candidate_params: candidateParams }
}

describe('SensitivityHeatmap', () => {
  it('fixed-param run (empty candidate_params across all folds) renders honest empty-state, not a blank grid', () => {
    render(
      <SensitivityHeatmap
        folds={[
          { fold_id: 1, params: { threshold: 0.5 }, candidate_params: [] },
          { fold_id: 2, params: { threshold: 0.5 }, candidate_params: null },
        ]}
      />
    )
    expect(screen.getByText(/sin búsqueda de parámetros — parámetros fijos/)).toBeInTheDocument()
  })

  it('absent candidate_params (undefined) across all folds also renders empty-state', () => {
    render(
      <SensitivityHeatmap
        folds={[{ fold_id: 1, params: { threshold: 0.5 } }]}
      />
    )
    expect(screen.getByText(/sin búsqueda de parámetros — parámetros fijos/)).toBeInTheDocument()
  })

  it('missing/null folds prop renders empty-state without crashing', () => {
    render(<SensitivityHeatmap folds={null} />)
    expect(screen.getByText(/sin búsqueda de parámetros — parámetros fijos/)).toBeInTheDocument()
  })

  it('a stable numeric param (low CV) reads "stable"', () => {
    render(
      <SensitivityHeatmap
        folds={[
          foldWith({ threshold: 0.50 }),
          foldWith({ threshold: 0.51 }),
          foldWith({ threshold: 0.50 }),
        ]}
      />
    )
    expect(screen.getByText('threshold')).toBeInTheDocument()
    expect(screen.getByText(/\(estable\)/)).toBeInTheDocument()
  })

  it('a single-fold numeric param (n=1) reads inconclusive/neutral, NOT stable-green', () => {
    render(<SensitivityHeatmap folds={[foldWith({ threshold: 0.5 })]} />)
    const cell = screen.getByText(/n=1 \(no concluyente\)/)
    expect(cell).toBeInTheDocument()
    expect(cell).toHaveStyle({ background: '#4b5563' })
  })

  it('a single-fold categorical param (n=1) reads inconclusive/neutral, NOT stable-green', () => {
    render(<SensitivityHeatmap folds={[foldWith({ mode: 'trend' })]} />)
    const cell = screen.getByText(/n=1 \(no concluyente\)/)
    expect(cell).toBeInTheDocument()
    expect(cell).toHaveStyle({ background: '#4b5563' })
  })

  it('an unstable numeric param (high CV / wide spread) reads "unstable"', () => {
    render(
      <SensitivityHeatmap
        folds={[
          foldWith({ threshold: 0.1 }),
          foldWith({ threshold: 5.0 }),
          foldWith({ threshold: 0.05 }),
        ]}
      />
    )
    expect(screen.getByText(/\(inestable\)/)).toBeInTheDocument()
  })

  it('non-numeric (categorical) param computes mode share', () => {
    render(
      <SensitivityHeatmap
        folds={[
          foldWith({ mode: 'trend' }),
          foldWith({ mode: 'trend' }),
          foldWith({ mode: 'range' }),
        ]}
      />
    )
    expect(screen.getByText(/cuota modal/)).toBeInTheDocument()
  })

  it('renders one row per distinct param key across folds', () => {
    render(
      <SensitivityHeatmap
        folds={[
          foldWith({ threshold: 0.5, lookback: 20 }),
          foldWith({ threshold: 0.5, lookback: 22 }),
        ]}
      />
    )
    expect(screen.getByText('threshold')).toBeInTheDocument()
    expect(screen.getByText('lookback')).toBeInTheDocument()
  })
})
