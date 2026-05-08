import { useEffect, useRef } from 'react'
import { useLocation } from 'react-router-dom'
import DomTable from '../components/DomTable'
// SignalPanel, StrategiesTable, SignalHistoryTable, P1AlertsPanel removidos del dashboard
import OITable from '../components/OITable'
import AggressiveOrders from '../components/AggressiveOrders'
import WhalePercentiles from '../components/WhalePercentiles'
import LiquidationsTable from '../components/LiquidationsTable'
import PriceLevelsTable from '../components/PriceLevelsTable'
import VwapMultiTable from '../components/VwapMultiTable'
import VolumeProfileTable from '../components/VolumeProfileTable'
// NakedVpocsTable removida — info de naked VPOCs integrada en VolumeProfileTable
import NetPositionTable from '../components/NetPositionTable'
import VolumeAnalysisTable from '../components/VolumeAnalysisTable'
import TradeActivityTable from '../components/TradeActivityTable'
import FootprintLiveTable from '../components/FootprintLiveTable'
import PassiveLevelsTable from '../components/PassiveLevelsTable'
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
import SignalsHistoryPanel from '../components/signals/SignalsHistoryPanel'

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
        className="trading-layout-scroll"
        style={{
          height: '100%',
          overflowX: 'auto',
          overflowY: 'hidden',
        }}
      >
        <div
          className="responsive-grid"
          style={{
            height: '100%',
            display: 'grid',
            gridTemplateColumns: '380px minmax(380px, 440px) minmax(320px, 420px) minmax(480px, 540px) minmax(760px, 1fr)',
            gap: '8px',
            padding: '8px',
            width: '100%',
            minWidth: '2320px',
            boxSizing: 'border-box',
          }}
        >
          {/* Columna 1 — Órdenes Agresivas + Percentiles Whale */}
          <div id="panel-aggressive" className="fixed-dashboard-column" style={{ overflow: 'hidden', height: '100%', width: '380px', display: 'flex', flexDirection: 'column', gap: '6px' }}>
            {/* Tabla grande: órdenes ≥ 0.01 BTC (crece para llenar espacio disponible) */}
            <div style={{ flex: '1 1 0', minHeight: 0, overflow: 'hidden' }}>
              <AggressiveOrders defaultThreshold={0.01} showSelector={true} title="ÓRDENES AGRESIVAS" />
            </div>
            {/* Tabla pequeña: solo whales ≥ 1 BTC */}
            <div style={{ flex: '0 0 260px', overflow: 'hidden' }}>
              <AggressiveOrders defaultThreshold={1.0} showSelector={false} title="WHALES ≥ 1 BTC" />
            </div>
            {/* Panel de percentiles whale */}
            <div style={{ flex: '0 0 auto', overflow: 'hidden' }}>
              <WhalePercentiles />
            </div>
          </div>

          {/* Columna 2 — DOM + OB Depth */}
          <div className="fixed-dashboard-column" style={{ overflow: 'hidden', height: '100%', display: 'flex', flexDirection: 'column', gap: '8px', minWidth: '380px' }}>
            <div id="panel-dom" style={{ overflow: 'hidden', flex: '1 1 0', minHeight: 0 }}>
              <DomTable />
            </div>
            <div id="panel-obdepth" style={{ overflow: 'hidden', flex: '0 0 170px' }}>
              <OBDepthTable />
            </div>
          </div>

          {/* Columna 3 — Footprint Live (60%) + Passive Levels (40%) */}
          <div id="col-3-stack" className="fixed-dashboard-column" style={{
            display: 'flex',
            flexDirection: 'column',
            height: '100%',
            gap: '8px',
            overflow: 'hidden',
            minWidth: '320px',
          }}>
            <div id="panel-footprint-live" style={{ flex: '1 1 60%', minHeight: '240px', overflow: 'hidden' }}>
              <FootprintLiveTable />
            </div>
            <div id="panel-passive-levels" style={{ flex: '1 1 40%', minHeight: '220px', overflow: 'hidden' }}>
              <PassiveLevelsTable />
            </div>
          </div>

          {/* Columna 4 — Señales Históricas + Volume Analysis + Trade Activity */}
          <div id="col-signals-stack" className="fixed-dashboard-column" style={{
            display: 'flex',
            flexDirection: 'column',
            height: '100%',
            gap: '8px',
            overflow: 'hidden',
            minWidth: '480px',
          }}>
            <div id="panel-signals" style={{ flex: 1, minHeight: 0, overflow: 'hidden' }}>
              <SignalsHistoryPanel />
            </div>
            <div id="panel-volume" style={{ flexShrink: 0, overflow: 'hidden' }}>
              <VolumeAnalysisTable />
            </div>
            <div id="panel-trades" style={{ flexShrink: 0, overflow: 'hidden' }}>
              <TradeActivityTable />
            </div>
          </div>

          {/* Columna 5 — Resto de indicadores */}
          <div
            ref={col3Ref}
            className="indicator-column-container"
            style={{
              display: 'flex',
              flexDirection: 'column',
              gap: '8px',
              overflowY: 'auto',
              overflowX: 'hidden',
              minWidth: '760px',
              width: '100%',
              containerType: 'inline-size',
              containerName: 'indicator-column',
            }}
          >
            {/* ── Fila 1: Price Levels (full width) ── */}
            <div
              id="panel-levels-row"
              className="indicator-row"
              style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr)', gap: '8px', alignItems: 'stretch' }}
            >
              <div id="panel-levels" className="indicator-panel-shell indicator-panel-shell--compact"><PriceLevelsTable /></div>
            </div>
            <div className="indicator-row indicator-row--pair" style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: '8px', alignItems: 'stretch' }}>
              <div id="panel-vwap" className="indicator-panel-shell indicator-panel-shell--wide"><VwapMultiTable /></div>
              <div id="panel-vp" className="indicator-panel-shell indicator-panel-shell--wide"><VolumeProfileTable /></div>
            </div>
            <div className="indicator-row indicator-row--pair" style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: '8px', alignItems: 'start' }}>
              <div id="panel-oi" className="indicator-panel-shell indicator-panel-shell--wide"><OITable /></div>
              <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', minWidth: 0 }}>
                <div id="panel-netpos" className="indicator-panel-shell indicator-panel-shell--wide"><NetPositionTable /></div>
                <div id="panel-raw-liq" className="indicator-panel-shell indicator-panel-shell--wide"><LiquidationsTable /></div>
              </div>
            </div>

            {/* ── Delta + CVD lado a lado ── */}
            <div className="indicator-row indicator-row--pair indicator-row--delta" style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1.4fr) minmax(0, 0.85fr)', gap: '8px', alignItems: 'stretch', minHeight: '420px' }}>
              <div id="panel-delta" className="indicator-panel-shell indicator-panel-shell--delta"><DeltaEnhancedTable /></div>
              <div id="panel-cvd" className="indicator-panel-shell indicator-panel-shell--wide"><CVDTable /></div>
            </div>

            {/* ── Imbalance + Absorción ── */}
            <div className="indicator-row indicator-row--pair" style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: '8px', alignItems: 'stretch' }}>
              <div id="panel-imbalance" className="indicator-panel-shell indicator-panel-shell--wide"><ImbalanceTable /></div>
              <div id="panel-absorption" className="indicator-panel-shell indicator-panel-shell--wide"><AbsorptionTable /></div>
            </div>

            {/* ── Módulo 3.1 — Order Flow ── */}
            <div id="panel-liq"><LiquidationsEnhanced /></div> {/* interpreted TF summaries */}
            <div className="indicator-row indicator-row--pair" style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(0, 1fr)', gap: '8px', alignItems: 'stretch' }}>
              <div id="panel-trapped" className="indicator-panel-shell indicator-panel-shell--wide"><TrappedTradersTable /></div>
              <div id="panel-sweeps" className="indicator-panel-shell indicator-panel-shell--wide"><SweepTable /></div>
            </div>

            {/* ── Módulo 3.2 — Profundidad ── */}
            <DepthAlertsPanel />
            <DepthSignalsPanel />
          </div>
        </div>
      </div>

      <style>{`
        .fixed-dashboard-column {
          flex-shrink: 0;
        }

        .indicator-panel-shell {
          min-width: 0;
          width: 100%;
          overflow-x: auto;
          overflow-y: hidden;
        }

        .indicator-panel-shell--compact {
          min-width: 280px;
        }

        .indicator-panel-shell--wide {
          min-width: 340px;
        }

        .indicator-panel-shell--delta {
          min-width: 420px;
        }

        @container indicator-column (max-width: 1180px) {
          .indicator-row--triple {
            grid-template-columns: minmax(0, 1fr) !important;
          }
        }

        @container indicator-column (max-width: 1380px) {
          .indicator-row--pair {
            grid-template-columns: minmax(0, 1fr) !important;
          }

          .indicator-row--delta {
            min-height: 0 !important;
          }
        }
      `}</style>
    </>
  )
}
