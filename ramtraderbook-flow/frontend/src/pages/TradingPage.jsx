import DomTable from '../components/DomTable'
import SignalPanel from '../components/SignalPanel'
import StrategiesTable from '../components/StrategiesTable'
import SignalHistoryTable from '../components/SignalHistoryTable'
import P1AlertsPanel from '../components/P1AlertsPanel'
import DeltaTable from '../components/DeltaTable'
// VwapTable removida — unificada en VwapMultiTable
import OITable from '../components/OITable'
import AggressiveOrders from '../components/AggressiveOrders'
import LiquidationsTable from '../components/LiquidationsTable'
import PriceLevelsTable from '../components/PriceLevelsTable'
import VwapMultiTable from '../components/VwapMultiTable'
import VolumeProfileTable from '../components/VolumeProfileTable'
// NakedVpocsTable removida — info de naked VPOCs integrada en VolumeProfileTable
import NetPositionTable from '../components/NetPositionTable'
import VolumeAnalysisTable from '../components/VolumeAnalysisTable'
import TradeActivityTable from '../components/TradeActivityTable'
import DeltaEnhancedTable from '../components/DeltaEnhancedTable'
import CVDTable from '../components/CVDTable'
import AbsorptionTable from '../components/AbsorptionTable'
import LiquidationsEnhanced from '../components/LiquidationsEnhanced'
import TrappedTradersTable from '../components/TrappedTradersTable'
import SweepTable from '../components/SweepTable'
import DepthAlertsPanel from '../components/DepthAlertsPanel'
import OBDepthTable from '../components/OBDepthTable'
import DepthSignalsPanel from '../components/DepthSignalsPanel'

export default function TradingPage() {
  return (
    <>
      <div
        className="responsive-grid"
        style={{
          height: '100%',
          overflow: 'hidden',
          display: 'grid',
          gridTemplateColumns: '300px minmax(380px, 440px) 1fr',
          gap: '8px',
          padding: '8px',
        }}
      >
        {/* Columna 1 — Órdenes Agresivas */}
        <div style={{ overflow: 'hidden', height: '100%' }}>
          <AggressiveOrders />
        </div>

        {/* Columna 2 — DOM (ancho fijo, no tan grande) */}
        <div style={{ overflow: 'hidden', height: '100%' }}>
          <DomTable />
        </div>

        {/* Columna 3 — Resto de indicadores */}
        <div
          style={{
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
            overflowY: 'auto',
            overflowX: 'hidden',
            minWidth: 0,
          }}
        >
          {/* ── Volumen y estructura de precio (prioridad visual) ── */}
          <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 27fr) minmax(0, 30fr) minmax(0, 43fr)', gap: '8px', alignItems: 'stretch' }}>
            <div style={{ display: 'flex', overflow: 'hidden', minWidth: 0 }}><VolumeAnalysisTable /></div>
            <div style={{ display: 'flex', overflow: 'hidden', minWidth: 0 }}><TradeActivityTable /></div>
            <div style={{ display: 'flex', overflow: 'hidden', minWidth: 0 }}><PriceLevelsTable /></div>
          </div>
          <div style={{ display: 'flex', gap: '8px', alignItems: 'stretch' }}>
            <div style={{ flex: 1, display: 'flex' }}><VwapMultiTable /></div>
            <div style={{ flex: 1, display: 'flex' }}><VolumeProfileTable /></div>
          </div>
          <div style={{ display: 'flex', gap: '8px' }}>
            <div style={{ flex: 1 }}><OITable /></div>
            <div style={{ flex: 1 }}><NetPositionTable /></div>
          </div>

          {/* ── Señales y contexto ─────────────────────────────── */}
          <SignalPanel />
          <StrategiesTable />
          <SignalHistoryTable />
          <P1AlertsPanel />

          {/* ── Módulo 3.1 — Order Flow ────────────────────────── */}
          <DeltaTable />
          <DeltaEnhancedTable />
          <CVDTable />
          <AbsorptionTable />
          <LiquidationsTable />
          <LiquidationsEnhanced />
          <TrappedTradersTable />
          <SweepTable />

          {/* ── Módulo 3.2 — Profundidad ───────────────────────── */}
          <DepthAlertsPanel />
          <OBDepthTable />
          <DepthSignalsPanel />
        </div>
      </div>

      <style>{`
        @media (max-width: 1400px) {
          .responsive-grid {
            grid-template-columns: 260px 1fr 1fr !important;
          }
        }
        @media (max-width: 1200px) {
          .responsive-grid {
            grid-template-columns: 1fr !important;
            overflow-y: auto !important;
            overflow-x: hidden !important;
          }
        }
      `}</style>
    </>
  )
}
