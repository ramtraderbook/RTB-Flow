/**
 * panelRegistry.ts — single source of truth for every dockable panel across
 * columns 1-5.
 *
 * Stage 1 only registered Column 5's panels (`Column5Panel`). Stage 2 widens
 * `PANEL_REGISTRY` to describe ALL panels in columns 1-5 so:
 *   - the `fixed`-mode render (`TradingPage.tsx`'s hardcoded columns 1-4 +
 *     Stage-1 col5 branch) stays untouched and keeps reading its own JSX;
 *   - the `dockable`-mode render (Stage 2, `TradingPage.tsx`) and
 *     `workspaceStore.ts` (placement store) can compute registry defaults /
 *     merge persisted state / render any column from ONE list.
 *
 * `PanelDef` replaces the narrower Stage-1 `Column5Panel` shape (kept as a
 * type alias below for any lingering import). New fields: `defaultColumn`,
 * `defaultOrder`, `sizing`, `props`, `minHeight`.
 */
import type { ComponentType } from 'react'
import PriceLevelsTable from '../components/PriceLevelsTable'
import VwapMultiTable from '../components/VwapMultiTable'
import VolumeProfileTable from '../components/VolumeProfileTable'
import OITable from '../components/OITable'
import NetPositionTable from '../components/NetPositionTable'
import LiquidationsTable from '../components/LiquidationsTable'
import DeltaEnhancedTable from '../components/DeltaEnhancedTable'
import CVDTable from '../components/CVDTable'
import ImbalanceTable from '../components/ImbalanceTable'
import AbsorptionTable from '../components/AbsorptionTable'
import LiquidationsEnhanced from '../components/LiquidationsEnhanced'
import TrappedTradersTable from '../components/TrappedTradersTable'
import SweepTable from '../components/SweepTable'
import DepthAlertsPanel from '../components/DepthAlertsPanel'
import DepthSignalsPanel from '../components/DepthSignalsPanel'
import AggressiveOrders from '../components/AggressiveOrders'
import WhalePercentiles from '../components/WhalePercentiles'
import DomTable from '../components/DomTable'
import OBDepthTable from '../components/OBDepthTable'
import FootprintLiveTable from '../components/FootprintLiveTable'
import DomPanel from '../components/DomPanel'
import SignalsHistoryPanel from '../components/signals/SignalsHistoryPanel'
import VolumeAnalysisTable from '../components/VolumeAnalysisTable'
import TradeActivityTable from '../components/TradeActivityTable'
import HourlyFlowPanel from '../components/HourlyFlowPanel'

export type SizingKind = 'grow' | 'fixed'

export interface PanelDef {
  panelId: string
  label: string
  group: string
  Component: ComponentType<any>
  props?: Record<string, unknown>
  defaultColumn: 1 | 2 | 3 | 4 | 5
  defaultOrder: number
  sizing: SizingKind
  minHeight?: number
  /** Column-5-only container-query shell classes (Stage 1, unchanged). */
  shell?: string
  /**
   * Column-5-only short key (Stage 1's `Column5Panel.id`), used by
   * `TradingPage.tsx`'s per-table visibility picker (`visibleTables`,
   * `rtb.column5.visibleTables.v3`) — distinct from the stable `panelId`
   * anchor. Undefined for columns 1-4 (no per-panel visibility toggle).
   */
  id?: string
}

/** @deprecated Stage 1 name — kept as an alias, use `PanelDef`. */
export type Column5Panel = PanelDef

export const PANEL_REGISTRY: PanelDef[] = [
  // ── Column 1 — Aggressive Orders (x2) + Whale Percentiles ──
  {
    panelId: 'panel-aggressive',
    label: 'Órdenes Agresivas',
    group: 'Columna 1',
    Component: AggressiveOrders,
    props: { defaultThreshold: 0.01, showSelector: true, title: 'ÓRDENES AGRESIVAS', storeKey: 'aggressiveOrders' },
    defaultColumn: 1,
    defaultOrder: 0,
    sizing: 'grow',
  },
  {
    panelId: 'panel-whales',
    label: 'Whales ≥ 1 BTC',
    group: 'Columna 1',
    Component: AggressiveOrders,
    props: { defaultThreshold: 1.0, showSelector: false, title: 'WHALES ≥ 1 BTC', storeKey: 'whaleOrders' },
    defaultColumn: 1,
    defaultOrder: 1,
    sizing: 'grow',
  },
  {
    panelId: 'panel-whale-pct',
    label: 'Whale Percentiles',
    group: 'Columna 1',
    Component: WhalePercentiles,
    defaultColumn: 1,
    defaultOrder: 2,
    sizing: 'fixed',
  },

  // ── Column 2 — DOM + OB Depth ──
  {
    panelId: 'panel-dom',
    label: 'DOM',
    group: 'Columna 2',
    Component: DomTable,
    defaultColumn: 2,
    defaultOrder: 0,
    sizing: 'grow',
  },
  {
    panelId: 'panel-obdepth',
    label: 'OB Depth',
    group: 'Columna 2',
    Component: OBDepthTable,
    defaultColumn: 2,
    defaultOrder: 1,
    sizing: 'fixed',
  },

  // ── Column 3 — Footprint Live + Passive Levels (DOM Panel) ──
  {
    panelId: 'panel-footprint-live',
    label: 'Live Footprint',
    group: 'Columna 3',
    Component: FootprintLiveTable,
    defaultColumn: 3,
    defaultOrder: 0,
    sizing: 'grow',
    minHeight: 280,
  },
  {
    panelId: 'panel-passive-levels',
    label: 'Passive Levels',
    group: 'Columna 3',
    Component: DomPanel,
    defaultColumn: 3,
    defaultOrder: 1,
    sizing: 'grow',
    minHeight: 280,
  },

  // ── Column 4 — Signals History + Volume Analysis + Trade Activity ──
  {
    panelId: 'panel-signals',
    label: 'Histórico de Señales',
    group: 'Columna 4',
    Component: SignalsHistoryPanel,
    defaultColumn: 4,
    defaultOrder: 0,
    sizing: 'grow',
  },
  {
    panelId: 'panel-volume',
    label: 'Volume Analysis',
    group: 'Columna 4',
    Component: VolumeAnalysisTable,
    defaultColumn: 4,
    defaultOrder: 1,
    sizing: 'fixed',
  },
  {
    panelId: 'panel-trades',
    label: 'Trade Activity',
    group: 'Columna 4',
    Component: TradeActivityTable,
    defaultColumn: 4,
    defaultOrder: 2,
    sizing: 'fixed',
  },

  // ── Column 5 — Indicator column (Stage 1 set, preserved as-is) ──
  // `id` is the Stage-1 short key (distinct from `panelId`) that
  // TradingPage.tsx's per-table visibility picker keys off of.
  { id: 'levels', panelId: 'panel-levels', label: 'Price Levels', group: 'Core', Component: PriceLevelsTable, defaultColumn: 5, defaultOrder: 0, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--compact' },
  { id: 'vwap', panelId: 'panel-vwap', label: 'VWAP', group: 'Core', Component: VwapMultiTable, defaultColumn: 5, defaultOrder: 1, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'vp', panelId: 'panel-vp', label: 'Volume Profile', group: 'Core', Component: VolumeProfileTable, defaultColumn: 5, defaultOrder: 2, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'oi', panelId: 'panel-oi', label: 'Open Interest', group: 'Core', Component: OITable, defaultColumn: 5, defaultOrder: 3, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'netpos', panelId: 'panel-netpos', label: 'Net Position (Top L/S)', group: 'Order Flow', Component: NetPositionTable, defaultColumn: 5, defaultOrder: 4, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'raw-liq', panelId: 'panel-raw-liq', label: 'Raw Liquidations', group: 'Order Flow', Component: LiquidationsTable, defaultColumn: 5, defaultOrder: 5, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'delta', panelId: 'panel-delta', label: 'Delta', group: 'Order Flow', Component: DeltaEnhancedTable, defaultColumn: 5, defaultOrder: 6, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--delta' },
  { id: 'cvd', panelId: 'panel-cvd', label: 'CVD', group: 'Order Flow', Component: CVDTable, defaultColumn: 5, defaultOrder: 7, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'imbalance', panelId: 'panel-imbalance', label: 'Imbalance', group: 'Order Flow', Component: ImbalanceTable, defaultColumn: 5, defaultOrder: 8, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'absorption', panelId: 'panel-absorption', label: 'Absorción', group: 'Order Flow', Component: AbsorptionTable, defaultColumn: 5, defaultOrder: 9, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'liq-of', panelId: 'panel-liq', label: 'Liquidations (OF)', group: 'Order Flow', Component: LiquidationsEnhanced, defaultColumn: 5, defaultOrder: 10, sizing: 'grow', shell: '' },
  { id: 'trapped', panelId: 'panel-trapped', label: 'Trapped Traders', group: 'Order Flow', Component: TrappedTradersTable, defaultColumn: 5, defaultOrder: 11, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'sweeps', panelId: 'panel-sweeps', label: 'Sweeps', group: 'Order Flow', Component: SweepTable, defaultColumn: 5, defaultOrder: 12, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'depth-alerts', panelId: 'panel-depth-alerts', label: 'Depth Alerts', group: 'Depth', Component: DepthAlertsPanel, defaultColumn: 5, defaultOrder: 13, sizing: 'grow', shell: '' },
  { id: 'depth-signals', panelId: 'panel-depth-signals', label: 'Depth Signals', group: 'Depth', Component: DepthSignalsPanel, defaultColumn: 5, defaultOrder: 14, sizing: 'grow', shell: '' },
  { id: 'hourly_flow', panelId: 'panel-hourly-flow', label: 'Flujo por hora', group: 'Order Flow', Component: HourlyFlowPanel, defaultColumn: 5, defaultOrder: 15, sizing: 'grow', shell: 'indicator-panel-shell indicator-panel-shell--wide' },
]

/** All panelIds whose `defaultColumn` is `col`, sorted by `defaultOrder`. */
export function panelsForColumn(col: 1 | 2 | 3 | 4 | 5): PanelDef[] {
  return PANEL_REGISTRY.filter((p) => p.defaultColumn === col).sort((a, b) => a.defaultOrder - b.defaultOrder)
}

/**
 * Default panel order (registry declaration order), by stable `panelId`,
 * scoped to a single column when `col` is given — Stage 1 behavior when
 * called with `col: 5` (or omitted, historically column-5-only callers).
 */
export function defaultOrder(col?: 1 | 2 | 3 | 4 | 5): string[] {
  if (col === undefined) return PANEL_REGISTRY.map((t) => t.panelId)
  return panelsForColumn(col).map((t) => t.panelId)
}
