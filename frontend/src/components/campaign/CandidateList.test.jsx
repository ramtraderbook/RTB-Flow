import { describe, it, expect, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import CandidateList from './CandidateList'

function candidate(overrides = {}) {
  return {
    candidate_id: 'cand-1',
    campaign_id: 'camp-1',
    state: 'CRIBADO_PASSED',
    yaml_path: 'backend/signals/strategies/momentum_long.yaml',
    yaml_sha256: 'abc123',
    owner_approval_ts_ms: null,
    created_at_ms: 1735689600000,
    updated_at_ms: 1735776000000,
    ...overrides,
  }
}

describe('CandidateList', () => {
  it('requires validated approval rather than a timestamp alone', () => {
    render(<CandidateList state={{ data: [candidate({ owner_approval_ts_ms: 123, inferred_parameters_approved: false })], loading: false, error: null }} selectedCandidateId={null} onSelect={vi.fn()} />)
    expect(screen.getByText(/Sin aprobación de owner/)).toBeInTheDocument()
    expect(screen.queryByText(/Aprobado por owner/)).not.toBeInTheDocument()
  })

  it('shows validated owner approval', () => {
    render(<CandidateList state={{ data: [candidate({ owner_approval_ts_ms: 123, inferred_parameters_approved: true })], loading: false, error: null }} selectedCandidateId={null} onSelect={vi.fn()} />)
    expect(screen.getByText(/Aprobado por owner/)).toBeInTheDocument()
  })

  it('renders a loading state', () => {
    render(<CandidateList state={{ data: null, loading: true, error: null }} selectedCandidateId={null} onSelect={vi.fn()} />)
    expect(screen.getByText(/Cargando candidatos/)).toBeInTheDocument()
  })

  it('renders an empty state', () => {
    render(<CandidateList state={{ data: [], loading: false, error: null }} selectedCandidateId={null} onSelect={vi.fn()} />)
    expect(screen.getByText(/no tiene candidatos/)).toBeInTheDocument()
  })

  it('renders the candidate current state verbatim as a badge', () => {
    render(
      <CandidateList
        state={{ data: [candidate({ state: 'CANDIDATE_REJECTED' })], loading: false, error: null }}
        selectedCandidateId={null}
        onSelect={vi.fn()}
      />,
    )
    expect(screen.getByText('CANDIDATE_REJECTED')).toBeInTheDocument()
  })

  it('omits the path line when the API returns null', () => {
    render(<CandidateList state={{ data: [candidate({ yaml_path: null })], loading: false, error: null }} selectedCandidateId={null} onSelect={vi.fn()} />)
    const option = screen.getByRole('option', { name: /cand-1/ })
    expect(option.querySelectorAll(':scope > span')).toHaveLength(1)
  })

  it('clicking a row calls onSelect with its candidate_id', async () => {
    const onSelect = vi.fn()
    render(
      <CandidateList
        state={{ data: [candidate()], loading: false, error: null }}
        selectedCandidateId={null}
        onSelect={onSelect}
      />,
    )
    await userEvent.click(screen.getByRole('option', { name: /cand-1/ }))
    expect(onSelect).toHaveBeenCalledWith('cand-1')
  })

  it('Judgment Day round 2 finding B: redacts a reserved oos_from/oos_to key smuggled inside candidate.yaml_path', () => {
    render(
      <CandidateList
        state={{
          data: [candidate({ yaml_path: '{"path": "strategies/x.yaml", "oos_from": "2026-07-01"}' })],
          loading: false,
          error: null,
        }}
        selectedCandidateId={null}
        onSelect={vi.fn()}
      />,
    )
    expect(screen.queryByText(/2026-07-01/)).not.toBeInTheDocument()
  })

  it('shows a readable warning with a red marker on a selected row', () => {
    render(<CandidateList state={{ data: [candidate({ yaml_path: '{"oos_from":"2026-07-01"}' })], loading: false, error: null }} selectedCandidateId="cand-1" onSelect={vi.fn()} />)
    const row = screen.getByRole('option', { selected: true })
    const warning = screen.getByRole('alert')
    expect(row).toContainElement(warning)
    expect(warning.style.color).toBe('var(--color-text)')
    expect(warning.querySelector('[aria-hidden="true"]')).toHaveStyle({ color: '#ef4444' })
    expect(screen.queryByText(/2026-07-01/)).not.toBeInTheDocument()
  })

  it('renders a 409 ReportIntegrityError banner distinctly (unusual here, but must never crash)', () => {
    render(
      <CandidateList
        state={{ data: null, loading: false, error: { status: 409, detail: 'evidence mismatch' } }}
        selectedCandidateId={null}
        onSelect={vi.fn()}
      />,
    )
    expect(screen.getByText(/ReportIntegrityError/)).toBeInTheDocument()
  })
})
it('keeps redaction warnings red on both unselected and striped rows', () => {
  const data = ['a', 'b', 'c'].map(candidate_id => candidate({ candidate_id, yaml_path: '{"oos_from":"2026-07-01"}' }))
  render(<CandidateList state={{ data, loading: false, error: null }} selectedCandidateId="c" onSelect={vi.fn()} />)
  const warnings = screen.getAllByRole('alert')
  for (const warning of warnings.slice(0, 2)) {
    expect(warning.style.color).toBe('rgb(239, 68, 68)')
    expect(warning).toHaveTextContent('⚠')
    expect(warning.querySelector('[aria-hidden="true"]')).toBeNull()
  }
  expect(warnings[2].style.color).toBe('var(--color-text)')
  expect(warnings[2].querySelector('[aria-hidden="true"]')).toHaveStyle({ color: '#ef4444' })
  expect(screen.queryByText(/2026-07-01/)).not.toBeInTheDocument()
})

