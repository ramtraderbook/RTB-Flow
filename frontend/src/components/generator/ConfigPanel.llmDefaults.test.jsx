import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import ConfigPanel from './ConfigPanel'
import { DEFAULT_CONFIG, buildLLMRunBody, useGeneratorStore } from '../../hooks/useGenerator'

describe('LLM generator defaults', () => {
  const initialState = useGeneratorStore.getState()

  beforeEach(() => {
    global.fetch = vi.fn(async () => ({ ok: true, status: 200, json: async () => ({}) }))
  })

  afterEach(() => {
    vi.restoreAllMocks()
    useGeneratorStore.setState(initialState, true)
  })

  it('starts on GPT 6.1 Sol through OpenCode Zen', () => {
    expect(DEFAULT_CONFIG.llm.provider).toBe('opencode_zen')
    expect(DEFAULT_CONFIG.llm.model).toBe('gpt-6.1-sol')
    const designer = buildLLMRunBody(DEFAULT_CONFIG).designer
    expect(designer.provider).toBe('opencode_zen')
    expect(designer.model).toBe('gpt-6.1-sol')
  })

  it('never requests a dry run from the web', () => {
    expect(buildLLMRunBody(DEFAULT_CONFIG).designer.dry_run).toBe(false)
  })

  it('does not show a Dry Run control that does nothing', () => {
    render(<ConfigPanel />)
    fireEvent.click(screen.getByText('LLM'))
    expect(screen.queryByText(/DRY RUN/i)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /INICIAR LLM$/ })).toBeInTheDocument()
  })
})
