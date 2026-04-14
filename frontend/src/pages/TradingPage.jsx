import { useEffect, useRef } from 'react'
import { useLocation } from 'react-router-dom'
import DomTable from '../components/DomTable'
// SignalPanel, StrategiesTable, SignalHistoryTable, P1AlertsPanel removidos del dashboard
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
import FootprintLiveTable from '../components/FootprintLiveTable'
import DeltaEnhancedTable from '../components/DeltaEnhancedTable'
import CVDTable from '../components/CVDTable'
import ImbalanceTable from '../components/ImbalanceTable'
import AbsorptionTable from '../components/AbsorptionTable'
import LiquidationsEnhanced from '../components/LiquidationsEnhanced'
import TrappedTradersTable from '../components/TrappedTradersTable'
import SweepTable from '../components/SweepTable'
import DepthAlertsPanel from '../components/DepthAlertsPanel'
import OBDepthTable from '../components/OBDepthTable'
import DepthSignalsPanel from '../components/DepthSignalsPanel'

export default function TradingPage() {
  const location = useLocation()
  const col3Ref = useRef(null)

  // Scroll al panel si la URL trae un hash (ej: /#panel-cvd desde AnalysisPage)
  useEffect(() => {
    const hash = location.hash // ej: "#panel-cvd"
    if (!hash) return

    // Pequeño delay para que los componentes terminen de renderizar
    const timer = setTimeout(() => {
      const panelId = hash.slice(1)
      const el = document.getElementById(panelId)
      if (!el) return

      // Paneles de col3 (el contenedor scrollable): scrollear dentro de col3Ref
      // Paneles de col1/col2 (overflow:hidden): solo hacer highlight visual
      const col3 = col3Ref.current
      if (col3 && col3.contains(el)) {
        // Calcular posición relativa al contenedor scrollable
        const containerRect = col3.getBoundingClientRect()
        const elRect = el.getBoundingClientRect()
        const offset = elRect.top - containerRect.top + col3.scrollTop - 8
        col3.scrollTo({ top: offset, behavior: 'smooth' })
      }

      // Highlight breve del panel destino (funciona para cualquier panel)
      el.style.outline = '2px solid #3b82f6'
      el.style.outlineOffset = '2px'
      el.style.borderRadius = '4px'
      el.style.transition = 'outline 0.3s ease'
      setTimeout(() => {
        el.style.outline = ''
        el.style.outlineOffset = ''
        el.style.borderRadius = ''
        el.style.transition = ''
      }, 1800)
    }, 150)

    return () => clearTimeout(timer)
  }, [location.hash])

  return (
    <>
      <div
        className="responsive-grid"
        style={{
          height: '100%',
          overflow: 'hidden',
          display: 'grid',
          gridTemplateColumns: '300px minmax(380px, 440px) minmax(320px, 420px) 1fr',
          gap: '8px',
          padding: '8px',
        }}
      >
        {/* Columna 1 — Órdenes Agresivas */}
        <div id="panel-aggressive" style={{ overflow: 'hidden', height: '100%' }}>
          <AggressiveOrders />
        </div>

        {/* Columna 2 — DOM + OB Depth */}
        <div style={{ overflow: 'hidden', height: '100%', display: 'flex', flexDirection: 'column', gap: '8px' }}>
          <div id="panel-dom" style={{ overflow: 'hidden', flex: '1 1 0', minHeight: 0 }}>
            <DomTable />
          </div>
          <div id="panel-obdepth" style={{ overflow: 'hidden', flex: '0 0 170px' }}>
            <OBDepthTable />
          </div>
        </div>

        {/* Columna 3 — Footprint Live */}
        <div id="panel-footprint-live" style={{ overflow: 'hidden', height: '100%' }}>
          <FootprintLiveTable />
        </div>

        {/* Columna 4 — Resto de indicadores */}
        <div
          ref={col3Ref}
          style={{
            display: 'flex',
            flexDirection: 'column',
            gap: '8px',
            overflowY: 'auto',
            overflowX: 'hidden',
            minWidth: 0,
          }}
        >
          {/* ── Volumen y estructura de precio ── */}
          <div
            id="panel-volume-row"
            className="responsive-volume-row"
            style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 27fr) minmax(0, 30fr) minmax(0, 43fr)', gap: '8px', alignItems: 'stretch' }}
          >
            <div id="panel-volume" style={{ display: 'flex', overflow: 'hidden', minWidth: 0 }}><VolumeAnalysisTable /></div>
            <div id="panel-trades" style={{ display: 'flex', overflow: 'hidden', minWidth: 0 }}><TradeActivityTable /></div>
            <div id="panel-levels" style={{ display: 'flex', overflow: 'hidden', minWidth: 0 }}><PriceLevelsTable /></div>
          </div>
          <div className="responsive-vwap-vp-row" style={{ display: 'flex', gap: '8px', alignItems: 'stretch' }}>
            <div id="panel-vwap" style={{ flex: 1, display: 'flex' }}><VwapMultiTable /></div>
            <div id="panel-vp" style={{ flex: 1, display: 'flex' }}><VolumeProfileTable /></div>
          </div>
          <div className="responsive-oi-row" style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: '8px', alignItems: 'start' }}>
            <div id="panel-oi" style={{ minWidth: 0 }}><OITable /></div>
            <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', minWidth: 0 }}>
              <div id="panel-netpos" style={{ minWidth: 0 }}><NetPositionTable /></div>
              <div id="panel-raw-liq" style={{ minWidth: 0 }}><LiquidationsTable /></div>
            </div>
          </div>

          {/* ── Delta + CVD lado a lado ── */}
          <div className="responsive-delta-cvd-row" style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1.4fr) minmax(0, 0.85fr)', gap: '8px', alignItems: 'stretch', minHeight: '420px' }}>
            <div id="panel-delta" style={{ display: 'flex', minWidth: 0, height: '100%' }}><DeltaEnhancedTable /></div>
            <div id="panel-cvd" style={{ display: 'flex', minWidth: 0, height: '100%' }}><CVDTable /></div>
          </div>

          {/* ── Imbalance + Absorción ── */}
          <div className="responsive-paired-row" style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: '8px', alignItems: 'stretch' }}>
            <div id="panel-imbalance" style={{ minWidth: 0 }}><ImbalanceTable /></div>
            <div id="panel-absorption" style={{ minWidth: 0 }}><AbsorptionTable /></div>
          </div>

          {/* ── Módulo 3.1 — Order Flow ── */}
          <div id="panel-liq"><LiquidationsEnhanced /></div> {/* interpreted TF summaries */}
          <div className="responsive-paired-row" style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: '8px', alignItems: 'stretch' }}>
            <div id="panel-trapped" style={{ minWidth: 0 }}><TrappedTradersTable /></div>
            <div id="panel-sweeps" style={{ minWidth: 0 }}><SweepTable /></div>
          </div>

          {/* ── Módulo 3.2 — Profundidad ── */}
          <DepthAlertsPanel />
          <DepthSignalsPanel />
        </div>
      </div>

      <style>{`
        @media (max-width: 1850px) {
          .responsive-grid {
            grid-template-columns: 260px minmax(300px, 340px) minmax(280px, 320px) minmax(520px, 1fr) !important;
          }
        }
        @media (max-width: 1650px) {
          .responsive-grid {
            grid-template-columns: 240px minmax(280px, 320px) minmax(260px, 300px) minmax(480px, 1fr) !important;
          }
        }
        @media (max-width: 1400px) {
          .responsive-grid {
            grid-template-columns: 260px minmax(340px, 1fr) minmax(300px, 380px) 1fr !important;
          }
        }
        @media (max-width: 1800px) {
          .responsive-vwap-vp-row,
          .responsive-delta-cvd-row,
          .responsive-oi-row,
          .responsive-paired-row {
            display: flex !important;
            flex-direction: column !important;
          }

          .responsive-delta-cvd-row {
            min-height: 0 !important;
          }
        }
        @media (max-width: 1700px) {
          .responsive-volume-row {
            grid-template-columns: minmax(0, 1fr) !important;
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
