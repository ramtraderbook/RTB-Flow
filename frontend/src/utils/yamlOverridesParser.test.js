/**
 * Tests for yamlOverridesParser — extracted from ConfigPanel.tsx so the
 * "Cargar desde YAML" derivation is unit-testable (JD Round 3 B-2 FIX 5).
 *
 * Regression: the old inline ternary
 *   yamlGetBool(trailing, 'enabled', yamlGetString(exitConfig, 'trailing') === 'null' ? false : false)
 * always defaulted to false regardless of the ternary condition, silently
 * turning trailing off when loading a YAML like `trailing: {type: breakeven}`
 * (documented format, no explicit `enabled:` key).
 */
import { describe, it, expect } from 'vitest'
import { parseOverridesFromYaml, yamlReplaceSection } from './yamlOverridesParser'

describe('parseOverridesFromYaml — trailing_enabled derivation', () => {
  it('defaults trailing_enabled to true when a trailing block exists without an explicit enabled key', () => {
    const yaml = [
      'name: my_strategy',
      'direction: LONG',
      'exit_config:',
      '  stop_loss:',
      '    type: pct_from_entry',
      '    value: 0.5',
      '  trailing:',
      '    type: breakeven',
    ].join('\n')
    const parsed = parseOverridesFromYaml(yaml)
    expect(parsed.trailing_enabled).toBe(true)
    expect(parsed.trailing_type).toBe('breakeven')
  })

  it('defaults trailing_enabled to false when no trailing block is present', () => {
    const yaml = [
      'name: my_strategy',
      'direction: LONG',
      'exit_config:',
      '  stop_loss:',
      '    type: pct_from_entry',
      '    value: 0.5',
    ].join('\n')
    const parsed = parseOverridesFromYaml(yaml)
    expect(parsed.trailing_enabled).toBe(false)
  })

  it('respects an explicit enabled: false inside the trailing block', () => {
    const yaml = [
      'name: my_strategy',
      'direction: LONG',
      'exit_config:',
      '  stop_loss:',
      '    type: pct_from_entry',
      '    value: 0.5',
      '  trailing:',
      '    enabled: false',
      '    type: structure',
    ].join('\n')
    const parsed = parseOverridesFromYaml(yaml)
    expect(parsed.trailing_enabled).toBe(false)
  })

  it('respects an explicit enabled: true inside the trailing block', () => {
    const yaml = [
      'name: my_strategy',
      'direction: LONG',
      'exit_config:',
      '  trailing:',
      '    enabled: true',
      '    type: percentage',
    ].join('\n')
    const parsed = parseOverridesFromYaml(yaml)
    expect(parsed.trailing_enabled).toBe(true)
  })

  it('returns null for empty yaml content', () => {
    expect(parseOverridesFromYaml('')).toBeNull()
    expect(parseOverridesFromYaml('   ')).toBeNull()
  })
})

describe('yamlReplaceSection — round-trip without duplicating the replaced block', () => {
  it('replaces a multiline top-level section entirely, leaving no duplicate header', () => {
    const yaml = [
      'name: my_strategy',
      'direction: LONG',
      'exit_config:',
      '  stop_loss:',
      '    type: pct_from_entry',
      '    value: 0.5',
      '  trailing:',
      '    type: breakeven',
      '  tp1_close_pct: 100',
      '  max_hold_seconds: 14400',
      '  context_invalidation: false',
      'position_size:',
      '  sizing_mode: convergence',
      '  base_pct: 1.0',
    ].join('\n')

    const newExitConfig = [
      'exit_config:',
      '  stop_loss:',
      '    type: pct_from_entry',
      '    value: 0.8',
      '  trailing:',
      '    enabled: true',
      '    type: structure',
      '  context_invalidation: true',
      '  exit_on_exhaustion: false',
      '  max_hold_seconds: 7200',
    ].join('\n')

    const patched = yamlReplaceSection(yaml, 'exit_config', newExitConfig)

    // (a) header appears exactly once
    const headerMatches = patched.match(/^exit_config:/gm) || []
    expect(headerMatches.length).toBe(1)

    // (b) new content present, old content gone
    expect(patched).toContain('value: 0.8')
    expect(patched).toContain('type: structure')
    expect(patched).not.toContain('value: 0.5')
    expect(patched).not.toContain('type: breakeven')

    // (c) sibling top-level section stays intact
    expect(patched).toContain('position_size:')
    expect(patched).toContain('  sizing_mode: convergence')
    expect(patched).toContain('  base_pct: 1.0')
  })

  it('replaces exit_config then position_size sequentially without duplicating either header', () => {
    const yaml = [
      'name: my_strategy',
      'direction: LONG',
      'exit_config:',
      '  stop_loss:',
      '    type: pct_from_entry',
      '    value: 0.5',
      '  trailing:',
      '    type: breakeven',
      '  tp1_close_pct: 100',
      '  max_hold_seconds: 14400',
      '  context_invalidation: false',
      'position_size:',
      '  sizing_mode: convergence',
      '  base_pct: 1.0',
      '  per_extra_optional: 0.25',
      '  max_pct: 2.5',
    ].join('\n')

    const newExitConfig = [
      'exit_config:',
      '  stop_loss:',
      '    type: pct_from_entry',
      '    value: 0.8',
      '  trailing:',
      '    enabled: false',
      '  context_invalidation: true',
      '  exit_on_exhaustion: false',
      '  max_hold_seconds: 7200',
    ].join('\n')

    const newPositionSize = [
      'position_size:',
      '  sizing_mode: fixed_usd',
      '  fixed_usd_amount: 100',
    ].join('\n')

    let patched = yaml
    patched = yamlReplaceSection(patched, 'exit_config', newExitConfig)
    patched = yamlReplaceSection(patched, 'position_size', newPositionSize)

    const exitHeaderMatches = patched.match(/^exit_config:/gm) || []
    const positionHeaderMatches = patched.match(/^position_size:/gm) || []
    expect(exitHeaderMatches.length).toBe(1)
    expect(positionHeaderMatches.length).toBe(1)

    // Old exit_config content must be fully gone (not duplicated below the new block)
    expect(patched).not.toContain('value: 0.5')
    expect(patched).not.toContain('type: breakeven')
    expect(patched).not.toContain('tp1_close_pct: 100')

    // Old position_size content must be fully gone
    expect(patched).not.toContain('sizing_mode: convergence')
    expect(patched).not.toContain('per_extra_optional: 0.25')
    expect(patched).not.toContain('max_pct: 2.5')

    // New content present
    expect(patched).toContain('value: 0.8')
    expect(patched).toContain('sizing_mode: fixed_usd')
    expect(patched).toContain('fixed_usd_amount: 100')
  })
})
