/**
 * panelRegistry.ts — registry of Column 5 (indicator column) panels.
 *
 * Hoisted out of `TradingPage.tsx` so it can be shared by:
 *   - the fixed-mode render (`COLUMN5_TABLES.filter(...).map(...)`, unchanged)
 *   - the dockable-mode workspace store (`workspaceStore.ts`), which needs a
 *     stable list of `panelId`s to compute defaults / merge against saved state
 *
 * `PANEL_REGISTRY` is the single source of truth for which panels exist in
 * Column 5. Stage 2 (columns 1-4 docking, out of scope for this change) would
 * extend this pattern with per-column registries.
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

export interface Column5Panel {
  id: string
  label: string
  group: string
  Component: ComponentType
  panelId: string
  shell: string
}

export const PANEL_REGISTRY: Column5Panel[] = [
  { id: 'levels',        label: 'Price Levels',              group: 'Core',        Component: PriceLevelsTable,    panelId: 'panel-levels',        shell: 'indicator-panel-shell indicator-panel-shell--compact' },
  { id: 'vwap',          label: 'VWAP',                      group: 'Core',        Component: VwapMultiTable,      panelId: 'panel-vwap',          shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'vp',            label: 'Volume Profile',            group: 'Core',        Component: VolumeProfileTable,  panelId: 'panel-vp',            shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'oi',            label: 'Open Interest',             group: 'Core',        Component: OITable,             panelId: 'panel-oi',            shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'netpos',        label: 'Net Position (Top L/S)',    group: 'Order Flow',  Component: NetPositionTable,    panelId: 'panel-netpos',        shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'raw-liq',       label: 'Raw Liquidations',          group: 'Order Flow',  Component: LiquidationsTable,   panelId: 'panel-raw-liq',       shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'delta',         label: 'Delta',                     group: 'Order Flow',  Component: DeltaEnhancedTable,  panelId: 'panel-delta',         shell: 'indicator-panel-shell indicator-panel-shell--delta' },
  { id: 'cvd',           label: 'CVD',                       group: 'Order Flow',  Component: CVDTable,            panelId: 'panel-cvd',           shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'imbalance',     label: 'Imbalance',                 group: 'Order Flow',  Component: ImbalanceTable,      panelId: 'panel-imbalance',     shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'absorption',    label: 'Absorción',                 group: 'Order Flow',  Component: AbsorptionTable,     panelId: 'panel-absorption',    shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'liq-of',        label: 'Liquidations (OF)',         group: 'Order Flow',  Component: LiquidationsEnhanced,panelId: 'panel-liq',           shell: '' },
  { id: 'trapped',       label: 'Trapped Traders',           group: 'Order Flow',  Component: TrappedTradersTable, panelId: 'panel-trapped',       shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'sweeps',        label: 'Sweeps',                    group: 'Order Flow',  Component: SweepTable,          panelId: 'panel-sweeps',        shell: 'indicator-panel-shell indicator-panel-shell--wide' },
  { id: 'depth-alerts',  label: 'Depth Alerts',              group: 'Depth',       Component: DepthAlertsPanel,    panelId: 'panel-depth-alerts',  shell: '' },
  { id: 'depth-signals', label: 'Depth Signals',             group: 'Depth',       Component: DepthSignalsPanel,   panelId: 'panel-depth-signals', shell: '' },
]

/** Default panel order (registry declaration order), by stable `panelId`. */
export function defaultOrder(): string[] {
  return PANEL_REGISTRY.map((t) => t.panelId)
}
