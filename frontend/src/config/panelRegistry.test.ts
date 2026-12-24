/**
 * Tests for panelRegistry.ts — Stage 2 all-column registry shape.
 */
import { describe, expect, it } from 'vitest'
import { PANEL_REGISTRY, panelsForColumn, defaultOrder } from './panelRegistry'

describe('panelRegistry — PANEL_REGISTRY shape', () => {
  it('every entry has a unique panelId', () => {
    const ids = PANEL_REGISTRY.map((p) => p.panelId)
    expect(new Set(ids).size).toBe(ids.length)
  })

  it('every entry has a valid defaultColumn (1-5)', () => {
    for (const p of PANEL_REGISTRY) {
      expect([1, 2, 3, 4, 5]).toContain(p.defaultColumn)
    }
  })

  it('every entry has a non-negative defaultOrder', () => {
    for (const p of PANEL_REGISTRY) {
      expect(p.defaultOrder).toBeGreaterThanOrEqual(0)
    }
  })

  it('every entry has sizing "grow" or "fixed"', () => {
    for (const p of PANEL_REGISTRY) {
      expect(['grow', 'fixed']).toContain(p.sizing)
    }
  })

  it("Column 1's two AggressiveOrders entries have distinct panelIds and distinct props.threshold", () => {
    const col1Aggressive = PANEL_REGISTRY.filter((p) => p.defaultColumn === 1 && p.Component.name === 'AggressiveOrders')
    expect(col1Aggressive).toHaveLength(2)
    const ids = col1Aggressive.map((p) => p.panelId)
    expect(new Set(ids).size).toBe(2)
    const thresholds = col1Aggressive.map((p) => p.props?.defaultThreshold)
    expect(new Set(thresholds).size).toBe(2)
  })

  it('DOM/footprint panels carry minHeight: 280', () => {
    const footprint = PANEL_REGISTRY.find((p) => p.panelId === 'panel-footprint-live')
    const passiveLevels = PANEL_REGISTRY.find((p) => p.panelId === 'panel-passive-levels')
    expect(footprint?.minHeight).toBe(280)
    expect(passiveLevels?.minHeight).toBe(280)
  })
})

describe('panelRegistry — panelsForColumn / defaultOrder', () => {
  it('panelsForColumn returns only that column, sorted by defaultOrder', () => {
    const col1 = panelsForColumn(1)
    expect(col1.map((p) => p.panelId)).toEqual(['panel-aggressive', 'panel-whales', 'panel-whale-pct'])
  })

  it('column 5 keeps its Stage-1 panel set and order', () => {
    const col5 = panelsForColumn(5)
    expect(col5.map((p) => p.panelId)).toEqual([
      'panel-levels', 'panel-vwap', 'panel-vp', 'panel-oi', 'panel-netpos',
      'panel-raw-liq', 'panel-delta', 'panel-cvd', 'panel-imbalance',
      'panel-absorption', 'panel-liq', 'panel-trapped', 'panel-sweeps',
      'panel-depth-alerts', 'panel-depth-signals', 'panel-hourly-flow',
    ])
  })

  it('registers the hourly flow panel in column 5 with id hourly_flow', () => {
    const def = PANEL_REGISTRY.find((p) => p.id === 'hourly_flow')
    expect(def).toMatchObject({
      panelId: 'panel-hourly-flow',
      label: 'Flujo por hora',
      defaultColumn: 5,
    })
    expect(panelsForColumn(5).map((p) => p.panelId)).toContain('panel-hourly-flow')
  })

  it('defaultOrder(col) matches panelsForColumn(col) panelIds', () => {
    for (const col of [1, 2, 3, 4, 5] as const) {
      expect(defaultOrder(col)).toEqual(panelsForColumn(col).map((p) => p.panelId))
    }
  })

  it('defaultOrder() with no column returns every registered panelId', () => {
    expect(defaultOrder()).toEqual(PANEL_REGISTRY.map((p) => p.panelId))
  })

  it('column 2 and column 4 entries match the expected panel sets', () => {
    expect(panelsForColumn(2).map((p) => p.panelId)).toEqual(['panel-dom', 'panel-obdepth'])
    expect(panelsForColumn(4).map((p) => p.panelId)).toEqual(['panel-signals', 'panel-volume', 'panel-trades'])
  })
})
