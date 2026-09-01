/**
 * Tests for nautilusDoctrine.ts — the frontend source of truth for backtest
 * trust levels. These tests are the SPEC: they mirror the backend classifier
 * `_classify_result()` (scripts/run_backtest_nautilus.py) and the config
 * validation in backend_nautilus/api/backtest_routes.py.
 */
import { describe, expect, it } from 'vitest'
import {
  predictResultClass,
  missingDays,
  configProblems,
  slippageRelevance,
  makerFeeRelevance,
  latencyRelevance,
  matchPreset,
  PRESETS,
  RESULT_CLASS_META,
  type DoctrineConfig,
  type ResultClass,
} from './nautilusDoctrine'

/**
 * A clean "Validación" config. Each test overrides only what it varies, so the
 * intent of every case is legible from its overrides alone.
 */
function makeConfig(overrides: Partial<DoctrineConfig> = {}): DoctrineConfig {
  return {
    executionMode: 'nautilus_trade_fill',
    plannerMode: 'strict',
    cacheMode: 'none',
    maxTicks: null,
    latencyMs: 0,
    legacyBarExits: false,
    parityReport: false,
    daysMissing: [],
    ...overrides,
  }
}

// ── predictResultClass ─────────────────────────────────────────────────────────

describe('predictResultClass — backend precedence chain', () => {
  it('nautilus_l2_fill → EXPERIMENTAL, sensitivity-only, certain', () => {
    const p = predictResultClass(makeConfig({ executionMode: 'nautilus_l2_fill' }))
    expect(p.resultClass).toBe('EXPERIMENTAL')
    expect(p.certain).toBe(true)
    expect(p.reasons.some((reason) => /sensitivity|promover/i.test(reason))).toBe(true)
  })

  it('nautilus_l2_fill wins over cache (precedence: L2 checked first)', () => {
    const p = predictResultClass(
      makeConfig({ executionMode: 'nautilus_l2_fill', cacheMode: 'nautilus_native' }),
    )
    expect(p.resultClass).toBe('EXPERIMENTAL')
    expect(p.certain).toBe(true)
  })

  it('nautilus_l2_fill wins over compat (precedence)', () => {
    const p = predictResultClass(
      makeConfig({ executionMode: 'nautilus_l2_fill' }),
    )
    // L2 branch returns before any compat consideration.
    expect(p.resultClass).toBe('EXPERIMENTAL')
  })

  it('cacheMode nautilus_native → SCREENING, certain (with compat exec)', () => {
    const p = predictResultClass(
      makeConfig({ cacheMode: 'nautilus_native', executionMode: 'compat_fixed_slippage' }),
    )
    expect(p.resultClass).toBe('SCREENING')
    expect(p.certain).toBe(true)
  })

  it('cacheMode nautilus_native wins over compat (SCREENING before COMPAT)', () => {
    // Even with a compat exec mode, cache pins SCREENING, not COMPAT.
    const p = predictResultClass(
      makeConfig({ cacheMode: 'nautilus_native', executionMode: 'compat_fixed_slippage' }),
    )
    expect(p.resultClass).toBe('SCREENING')
  })

  it('cache + non-compat exec → still SCREENING, and reasons mention the rejection', () => {
    const p = predictResultClass(
      makeConfig({ cacheMode: 'nautilus_native', executionMode: 'nautilus_trade_fill' }),
    )
    expect(p.resultClass).toBe('SCREENING')
    expect(p.certain).toBe(true)
    expect(p.reasons.some((r) => /rechazado/i.test(r))).toBe(true)
  })

  it('compat_fixed_slippage without cache → COMPAT, certain', () => {
    const p = predictResultClass(
      makeConfig({ executionMode: 'compat_fixed_slippage', cacheMode: 'none' }),
    )
    expect(p.resultClass).toBe('COMPAT')
    expect(p.certain).toBe(true)
  })

  it('nautilus_trade_fill + maxTicks > 0 → EXPERIMENTAL, certain', () => {
    const p = predictResultClass(makeConfig({ maxTicks: 10_000 }))
    expect(p.resultClass).toBe('EXPERIMENTAL')
    expect(p.certain).toBe(true)
  })

  it('nautilus_trade_fill + daysMissing non-empty → EXPERIMENTAL, certain', () => {
    const p = predictResultClass(makeConfig({ daysMissing: ['2026-03-05'] }))
    expect(p.resultClass).toBe('EXPERIMENTAL')
    expect(p.certain).toBe(true)
  })

  it('nautilus_trade_fill clean → VALIDATED, certain === false, demotionRisks non-empty', () => {
    const p = predictResultClass(makeConfig())
    expect(p.resultClass).toBe('VALIDATED')
    expect(p.certain).toBe(false)
    expect(p.demotionRisks.length).toBeGreaterThan(0)
  })

  it('maxTicks === 0 must NOT demote (0 is falsy — regression guard)', () => {
    const p = predictResultClass(makeConfig({ maxTicks: 0 }))
    expect(p.resultClass).toBe('VALIDATED')
  })

  it('maxTicks === null must NOT demote (null is not a number — regression guard)', () => {
    const p = predictResultClass(makeConfig({ maxTicks: null }))
    expect(p.resultClass).toBe('VALIDATED')
  })

  it("plannerMode 'warn' adds a planner demotionRisk", () => {
    const base = predictResultClass(makeConfig({ plannerMode: 'strict' }))
    const warn = predictResultClass(makeConfig({ plannerMode: 'warn' }))
    expect(warn.resultClass).toBe('VALIDATED')
    expect(warn.demotionRisks.length).toBe(base.demotionRisks.length + 1)
    expect(warn.demotionRisks.some((r) => /Modo del planner "warn"/.test(r))).toBe(true)
  })

  it("plannerMode 'compat' adds a planner demotionRisk", () => {
    const base = predictResultClass(makeConfig({ plannerMode: 'strict' }))
    const compat = predictResultClass(makeConfig({ plannerMode: 'compat' }))
    expect(compat.resultClass).toBe('VALIDATED')
    expect(compat.demotionRisks.length).toBe(base.demotionRisks.length + 1)
    expect(compat.demotionRisks.some((r) => /Modo del planner "compat"/.test(r))).toBe(true)
  })

  it("plannerMode 'strict' adds none of the planner risks", () => {
    const strict = predictResultClass(makeConfig({ plannerMode: 'strict' }))
    expect(strict.demotionRisks.some((r) => /Modo del planner/.test(r))).toBe(false)
    // Only the two unconditional risks (stale gates + SCREENING-tier actors).
    expect(strict.demotionRisks.length).toBe(2)
  })

  it('parityReport adds the BLOCKED-divergence demotionRisk', () => {
    const base = predictResultClass(makeConfig({ parityReport: false }))
    const parity = predictResultClass(makeConfig({ parityReport: true }))
    expect(parity.resultClass).toBe('VALIDATED')
    expect(parity.demotionRisks.length).toBe(base.demotionRisks.length + 1)
    expect(parity.demotionRisks.some((r) => /BLOCKED/.test(r))).toBe(true)
  })

  // FIX-1c: coverage that could not be checked must not yield a certain-clean VALIDATED.
  it('coverageKnown:false on an otherwise-clean native config → certain=false + coverage risk', () => {
    const p = predictResultClass(makeConfig({ coverageKnown: false }))
    expect(p.resultClass).toBe('VALIDATED')
    expect(p.certain).toBe(false)
    expect(p.demotionRisks.some((r) => /cobertura de datos es desconocida/i.test(r))).toBe(true)
  })

  it('coverageKnown undefined (=true) does not add the coverage risk (46-test compat)', () => {
    const p = predictResultClass(makeConfig())
    expect(p.demotionRisks.some((r) => /cobertura de datos es desconocida/i.test(r))).toBe(false)
  })

  // FIX-6: parity can drag even an EXPERIMENTAL native run down to BLOCKED, so the
  // maxTicks/daysMissing early-return branch is NOT certain when parity is on.
  it('maxTicks > 0 + parityReport → EXPERIMENTAL, certain=false, parity risk present', () => {
    const p = predictResultClass(makeConfig({ maxTicks: 10_000, parityReport: true }))
    expect(p.resultClass).toBe('EXPERIMENTAL')
    expect(p.certain).toBe(false)
    expect(p.demotionRisks.some((r) => /BLOCKED/.test(r))).toBe(true)
  })

  it('daysMissing + parityReport → EXPERIMENTAL, certain=false', () => {
    const p = predictResultClass(makeConfig({ daysMissing: ['2026-03-05'], parityReport: true }))
    expect(p.resultClass).toBe('EXPERIMENTAL')
    expect(p.certain).toBe(false)
  })
})

// ── missingDays ────────────────────────────────────────────────────────────────

describe('missingDays', () => {
  it('returns [] on an empty range boundary (missing from/to)', () => {
    expect(missingDays('', '2026-03-05', ['2026-03-01'])).toEqual([])
    expect(missingDays('2026-03-01', '', ['2026-03-01'])).toEqual([])
  })

  it('returns [] on an inverted range (from > to)', () => {
    expect(missingDays('2026-03-10', '2026-03-01', ['2026-03-05'])).toEqual([])
  })

  it('returns [] on empty availableDays', () => {
    expect(missingDays('2026-03-01', '2026-03-03', [])).toEqual([])
    expect(missingDays('2026-03-01', '2026-03-03', new Set())).toEqual([])
  })

  it('detects an INTERNAL hole (the reason it takes a set, not an envelope)', () => {
    const available = ['2026-03-01', '2026-03-03']
    expect(missingDays('2026-03-01', '2026-03-03', available)).toEqual(['2026-03-02'])
  })

  it('is inclusive on both endpoints', () => {
    // Nothing available in-range → both endpoints and the interior are missing.
    expect(missingDays('2026-03-01', '2026-03-03', ['2026-02-28'])).toEqual([
      '2026-03-01',
      '2026-03-02',
      '2026-03-03',
    ])
  })

  it('accepts an array', () => {
    expect(missingDays('2026-03-01', '2026-03-02', ['2026-03-01'])).toEqual(['2026-03-02'])
  })

  it('accepts a Set', () => {
    expect(missingDays('2026-03-01', '2026-03-02', new Set(['2026-03-01']))).toEqual([
      '2026-03-02',
    ])
  })

  it('crosses a month boundary correctly, in UTC', () => {
    const available = new Set(['2026-01-30', '2026-01-31', '2026-02-01', '2026-02-02'])
    expect(missingDays('2026-01-30', '2026-02-02', available)).toEqual([])
    // Drop the boundary day → it is reported.
    available.delete('2026-02-01')
    expect(missingDays('2026-01-30', '2026-02-02', available)).toEqual(['2026-02-01'])
  })

  it('crosses a leap day (2028-02-29) correctly, in UTC', () => {
    const available = new Set(['2028-02-28', '2028-03-01'])
    expect(missingDays('2028-02-28', '2028-03-01', available)).toEqual(['2028-02-29'])
  })

  it('respects the 3650-day guard without hanging', () => {
    // ~14 years — well past the guard. Must return within the guard, not loop forever.
    const out = missingDays('2000-01-01', '2014-01-01', ['2000-01-01'])
    expect(out.length).toBe(3650 - 1) // guard iterations minus the one available day
  })
})

// ── configProblems ─────────────────────────────────────────────────────────────

describe('configProblems', () => {
  it('l2 requires the explicit authority triple, not a fallback mode', () => {
    const problems = configProblems(makeConfig({ executionMode: 'nautilus_l2_fill' }))
    expect(problems.find((x) => x.field === 'executionMode')).toBeUndefined()
    expect(problems.filter((x) => x.severity === 'error').map((x) => x.field)).toEqual([
      'l2ManifestPath',
      'l2AuthorityPath',
      'l2ProjectId',
    ])
  })

  it('cache + non-compat exec → error on cacheMode', () => {
    const problems = configProblems(
      makeConfig({ cacheMode: 'nautilus_native', executionMode: 'nautilus_trade_fill' }),
    )
    const p = problems.find((x) => x.field === 'cacheMode')
    expect(p).toBeDefined()
    expect(p?.severity).toBe('error')
  })

  it('cache + compat exec → no cacheMode problem', () => {
    const problems = configProblems(
      makeConfig({ cacheMode: 'nautilus_native', executionMode: 'compat_fixed_slippage' }),
    )
    expect(problems.find((x) => x.field === 'cacheMode')).toBeUndefined()
  })

  it('maxTicks > 0 → warning', () => {
    const problems = configProblems(makeConfig({ maxTicks: 5000 }))
    const p = problems.find((x) => x.field === 'maxTicks')
    expect(p).toBeDefined()
    expect(p?.severity).toBe('warning')
  })

  it('maxTicks null → no maxTicks problem', () => {
    const problems = configProblems(makeConfig({ maxTicks: null }))
    expect(problems.find((x) => x.field === 'maxTicks')).toBeUndefined()
  })

  it('maxTicks 0 → no maxTicks problem', () => {
    const problems = configProblems(makeConfig({ maxTicks: 0 }))
    expect(problems.find((x) => x.field === 'maxTicks')).toBeUndefined()
  })

  it('plannerMode compat → warning', () => {
    const problems = configProblems(makeConfig({ plannerMode: 'compat' }))
    const p = problems.find((x) => x.field === 'plannerMode')
    expect(p).toBeDefined()
    expect(p?.severity).toBe('warning')
  })

  it('latencyMs > 0 with cache → warning (no-op there)', () => {
    const problems = configProblems(
      makeConfig({ latencyMs: 50, cacheMode: 'nautilus_native', executionMode: 'compat_fixed_slippage' }),
    )
    const p = problems.find((x) => x.field === 'latencyMs')
    expect(p).toBeDefined()
    expect(p?.severity).toBe('warning')
  })

  it('latencyMs > 0 without cache → no latency problem', () => {
    const problems = configProblems(makeConfig({ latencyMs: 50, cacheMode: 'none' }))
    expect(problems.find((x) => x.field === 'latencyMs')).toBeUndefined()
  })

  it('legacyBarExits → warning', () => {
    const problems = configProblems(makeConfig({ legacyBarExits: true }))
    const p = problems.find((x) => x.field === 'legacyBarExits')
    expect(p).toBeDefined()
    expect(p?.severity).toBe('warning')
  })

  it('a clean validation config → zero errors', () => {
    const problems = configProblems(makeConfig())
    expect(problems.filter((x) => x.severity === 'error')).toEqual([])
  })
})

// ── Field relevance ────────────────────────────────────────────────────────────

describe('slippageRelevance', () => {
  it('active only under compat_fixed_slippage', () => {
    expect(slippageRelevance({ executionMode: 'compat_fixed_slippage' }).active).toBe(true)
    expect(slippageRelevance({ executionMode: 'nautilus_trade_fill' }).active).toBe(false)
    expect(slippageRelevance({ executionMode: 'nautilus_l2_fill' }).active).toBe(false)
  })
})

describe('makerFeeRelevance', () => {
  it('active only for native fills with native bracket exits', () => {
    expect(
      makerFeeRelevance({ executionMode: 'nautilus_trade_fill', legacyBarExits: false }).active,
    ).toBe(true)
  })

  it('inactive when legacyBarExits is on (bar-close exit is a taker market order)', () => {
    expect(
      makerFeeRelevance({ executionMode: 'nautilus_trade_fill', legacyBarExits: true }).active,
    ).toBe(false)
  })

  it('inactive under compat fills', () => {
    expect(
      makerFeeRelevance({ executionMode: 'compat_fixed_slippage', legacyBarExits: false }).active,
    ).toBe(false)
  })
})

describe('latencyRelevance', () => {
  it('active only when there is no cache (cache replays no venue)', () => {
    expect(latencyRelevance({ cacheMode: 'none' }).active).toBe(true)
    expect(latencyRelevance({ cacheMode: 'nautilus_native' }).active).toBe(false)
  })
})

// ── Presets ────────────────────────────────────────────────────────────────────

describe('matchPreset', () => {
  it('every preset round-trips to itself', () => {
    for (const preset of PRESETS) {
      const cfg = makeConfig({ ...preset.config })
      expect(matchPreset(cfg)?.id).toBe(preset.id)
    }
  })

  it('a mutated config matches nothing', () => {
    // Take the validation preset and change one dimension away from every preset.
    const validation = PRESETS.find((p) => p.id === 'validation')!
    const cfg = makeConfig({ ...validation.config, maxTicks: 12345 })
    expect(matchPreset(cfg)).toBeNull()
  })

  it("each preset's declared 'yields' equals what predictResultClass actually produces", () => {
    for (const preset of PRESETS) {
      const cfg = makeConfig({ ...preset.config })
      expect(predictResultClass(cfg).resultClass).toBe(preset.yields)
    }
  })
})

// ── Metadata completeness ──────────────────────────────────────────────────────

describe('RESULT_CLASS_META', () => {
  it('has an entry for every ResultClass the predictor can return', () => {
    const classes: ResultClass[] = ['VALIDATED', 'SCREENING', 'COMPAT', 'EXPERIMENTAL', 'BLOCKED']
    for (const c of classes) {
      expect(RESULT_CLASS_META[c]).toBeDefined()
      expect(RESULT_CLASS_META[c].headline.length).toBeGreaterThan(0)
    }
  })
})
