import { expect, it } from 'vitest'
import { render, screen, within } from '@testing-library/react'
import ResultsSummary from './ResultsSummary'
it('labels completed AUTO and reports tested when generated is unavailable', () => {
  render(<ResultsSummary mode="auto" status="completed" run={{ run_id: 'gen_new', total_generated: 0, total_tested: 10, total_passed: 0 }} />)
  const summary = within(screen.getByRole('region', { name: 'Resumen de la corrida' }))
  expect(summary.getByText('Completada')).toBeVisible()
  expect(summary.getByText('10 testeadas')).toBeVisible()
  expect(summary.getByText('Generadas: Sin datos · requiere backend')).toBeVisible()
})
