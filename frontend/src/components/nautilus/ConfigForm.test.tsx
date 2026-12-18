/**
 * ConfigForm tests — the trust-preview form of the Nautilus backtester.
 *
 * The form is controlled, so a tiny harness holds the config state and merges
 * the patches ConfigForm emits, exactly as NautilusPanel does in production.
 */
import { useState } from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import ConfigForm, { buildRunRequest, DEFAULT_CONFIG, type FormConfig } from './ConfigForm'
import type { RunRequest } from './nautilusApi'

// The form fetches the saved-strategy list and validates YAML on demand.
vi.mock('./nautilusApi', () => ({
  listStrategies: vi.fn(() => Promise.resolve<string[]>([])),
  validateYaml: vi.fn(() => Promise.resolve({ valid: true, errors: [], warnings: [] })),
}))

function Harness({
  initial,
  onRun = () => {},
  coverageKnown = true,
}: {
  initial?: Partial<FormConfig>
  onRun?: (payload: RunRequest) => void
  coverageKnown?: boolean
}) {
  const [config, setConfig] = useState<FormConfig>({ ...DEFAULT_CONFIG, ...initial })
  return (
    <ConfigForm
      config={config}
      onChange={(patch) => setConfig((prev) => ({ ...prev, ...patch }))}
      onRun={onRun}
      onCancel={() => {}}
      isRunning={false}
      launching={false}
      dataRange={null}
      coverageKnown={coverageKnown}
      launchError={null}
    />
  )
}

beforeEach(() => {
  vi.clearAllMocks()
})

describe('ConfigForm — presets', () => {
  it('clicking the Cribado preset sets cache + compat and the trust preview shows SCREENING', () => {
    render(<Harness />)
    // Anchor on the preset's unique tagline: the word "Cribado" now also appears in
    // the LADDER_INTRO onboarding (FIX-12), so target the preset button directly.
    fireEvent.click(screen.getByText('Filtro rápido — ¿siquiera dispara?').closest('button')!)

    // Trust preview reflects the SCREENING prediction (unique headline).
    expect(screen.getByText('Solo señales — el PnL NO es real')).toBeInTheDocument()
    // Execution mode is now compat (its summary is the selected-option helper text).
    expect(screen.getByText('Fills de baseline con slippage fijo. Nunca se certifica.')).toBeInTheDocument()
    // Cache mode is now the Cribado cache (its summary helper text).
    expect(screen.getByText('Filtro rápido. Responde "¿genera señales?" y nada más.')).toBeInTheDocument()
  })
})

describe('ConfigForm — field relevance', () => {
  it('renders L2 as selectable with its experimental authority warning and inputs', () => {
    render(<Harness initial={{ executionMode: 'nautilus_l2_fill' }} />)
    const l2 = screen.getByText(/Fills L2 \(book-aware\)/) as HTMLOptionElement
    expect(l2.tagName).toBe('OPTION')
    expect(l2.disabled).toBe(false)
    expect(screen.getByRole('alert')).toHaveTextContent(/EXPERIMENTAL.*backtest/i)
    expect(screen.getByLabelText('Manifest L2')).toBeInTheDocument()
    expect(screen.getByLabelText('Autoridad L2')).toBeInTheDocument()
    expect(screen.getByLabelText('Proyecto L2')).toBeInTheDocument()
  })

  it('disables slippage under native fills and shows the reason', () => {
    render(<Harness />) // default executionMode is nautilus_trade_fill
    const slip = screen.getByDisplayValue('0.01') // slippagePct default
    expect(slip).toBeDisabled()
    const note = screen.getByText('Los fills nativos ejecutan contra ticks reales, así que este valor se ignora.')
    const label = screen.getByText('Slippage %')
    for (const text of [note, label]) {
      for (let element: HTMLElement | null = text; element; element = element.parentElement) {
        const opacity = window.getComputedStyle(element).opacity
        expect(opacity === '' || Number(opacity) >= 1).toBe(true)
      }
    }
  })

  it('keeps slippage editable for compat fills', () => {
    render(<Harness initial={{ executionMode: 'compat_fixed_slippage' }} />)
    expect(screen.getByDisplayValue('0.01')).toBeEnabled()
  })
})

describe('ConfigForm — regla de fill maker', () => {
  it('defaults to cross and submits touch when selected', () => {
    const onRun = vi.fn()
    render(<Harness initial={{ strategy: 'momentum_long' }} onRun={onRun} />)
    const selector = screen.getByRole('combobox', { name: 'Regla de fill LIMIT' })
    expect(selector).toHaveValue('cross')
    expect(screen.getByRole('option', { name: 'Cruce (conservadora)' })).toBeInTheDocument()
    expect(screen.getByText(/bloque execution.*solo gana con toque.*no es confiable/i)).toBeInTheDocument()
    const run = screen.getByRole('button', { name: 'CORRER BACKTEST' })
    fireEvent.click(run)
    expect(onRun).toHaveBeenLastCalledWith(expect.objectContaining({ limit_fill_rule: 'cross' }))
    fireEvent.change(selector, { target: { value: 'touch' } })
    expect(screen.getByRole('option', { name: 'Toque (optimista)' })).toBeInTheDocument()
    fireEvent.click(run)
    expect(onRun).toHaveBeenLastCalledWith(expect.objectContaining({ limit_fill_rule: 'touch' }))
  })

  it('does not send a maker rule in compat or Cribado', () => {
    const cfg = { ...DEFAULT_CONFIG, executionMode: 'compat_fixed_slippage' as const }
    expect(buildRunRequest(cfg)).not.toHaveProperty('limit_fill_rule')
    expect(buildRunRequest({ ...cfg, cacheMode: 'nautilus_native' })).not.toHaveProperty('limit_fill_rule')
  })
})

describe('buildRunRequest — L2 authority projection', () => {
  it('passes only the explicit L2 triple instead of a saved strategy or inline YAML', () => {
    const request = buildRunRequest({
      ...DEFAULT_CONFIG,
      executionMode: 'nautilus_l2_fill',
      strategy: 'ignored_legacy_strategy',
      l2ManifestPath: 'data/l2/replay.json',
      l2AuthorityPath: 'data/l2/authority.json',
      l2ProjectId: 'rtb',
    })

    expect(request).toMatchObject({
      execution_mode: 'nautilus_l2_fill',
      l2_manifest_path: 'data/l2/replay.json',
      l2_authority_path: 'data/l2/authority.json',
      l2_project_id: 'rtb',
    })
    expect(request.strategy).toBeUndefined()
    expect(request.yaml_content).toBeUndefined()
    expect(request).not.toHaveProperty('limit_fill_rule')
  })
})

describe('ConfigForm — trust preview demotions', () => {
  it('a Max Ticks value surfaces the EXPERIMENTAL prediction', () => {
    render(<Harness />)
    fireEvent.change(screen.getByPlaceholderText('sin límite'), { target: { value: '5000' } })
    // The EXPERIMENTAL result class is now predicted (unique headline).
    expect(screen.getByText('Algo degradó el run')).toBeInTheDocument()
    // ...and the reason names Max Ticks explicitly.
    expect(screen.getByText(/El Máximo de ticks = 5000 trunca el replay/)).toBeInTheDocument()
  })
})

describe('ConfigForm — RUN gating', () => {
  it('renders an explicit reason when RUN is disabled', () => {
    // No saved strategy selected (mock returns []), so RUN cannot fire.
    render(<Harness initial={{ activeTab: 'saved', strategy: '' }} />)
    expect(screen.getByText('El backtest no puede arrancar porque:')).toBeInTheDocument()
    expect(screen.getByText('Elegí una estrategia guardada.')).toBeInTheDocument()
  })

  // FIX-9: an empty maker fee is coerced to 0 (free TP fills) → block RUN.
  it('blocks RUN with a named reason when the maker fee is empty', () => {
    render(<Harness initial={{ strategy: 'momentum_long', makerFeesPct: '' }} />)
    expect(screen.getByText('La comisión maker está vacía.')).toBeInTheDocument()
  })

  // FIX-11: a fractional leverage silently truncates via parseInt in buildRunRequest.
  it('blocks RUN when leverage is not a whole number', () => {
    render(<Harness initial={{ strategy: 'momentum_long', leverage: '5.9' }} />)
    expect(screen.getByText('El apalancamiento debe ser un número entero.')).toBeInTheDocument()
  })
})

// FIX-1b: coverage that could not be checked shows a visible warning in place of
// the "Data available" line, so the trust preview is not silently trusted.
describe('ConfigForm — coverage unknown', () => {
  it('renders the coverage-unknown warning when coverageKnown is false', () => {
    render(<Harness initial={{ strategy: 'momentum_long' }} coverageKnown={false} />)
    expect(
      screen.getByText(/No se pudo verificar la cobertura de datos/),
    ).toBeInTheDocument()
  })
})
