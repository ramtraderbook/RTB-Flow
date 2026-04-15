import { useEffect, useRef, useState } from 'react'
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
  const col4Ref = useRef(null)
  const [col4Width, setCol4Width] = useState(0)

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

  useEffect(() => {
    if (!col4Ref.current || typeof ResizeObserver === 'undefined') return

    const ro = new ResizeObserver((entries) => {
      const entry = entries[0]
      const inlineSize = Array.isArray(entry.contentBoxSize)
        ? entry.contentBoxSize[0]?.inlineSize
        : entry.contentBoxSize?.inlineSize

      setCol4Width(Math.round(inlineSize || entry.contentRect.width || 0))
    })

    ro.observe(col4Ref.current)
    return () => ro.disconnect()
  }, [])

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
            gridTemplateColumns: '300px minmax(380px, 440px) minmax(320px, 420px) minmax(760px, 1fr)',
            gap: '8px',
            padding: '8px',
            width: '100%',
            minWidth: '1800px',
            boxSizing: 'border-box',
          }}
        >
          {/* Columna 1 — Órdenes Agresivas */}
          <div id="panel-aggressive" className="fixed-dashboard-column" style={{ overflow: 'hidden', height: '100%', width: '300px' }}>
            <AggressiveOrders />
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

          {/* Columna 3 — Footprint Live */}
          <div id="panel-footprint-live" className="fixed-dashboard-column" style={{ overflow: 'hidden', height: '100%', minWidth: '320px' }}>
            <FootprintLiveTable />
          </div>

          {/* Columna 4 — Resto de indicadores */}
          <div
            ref={(node) => {
              col3Ref.current = node
              col4Ref.current = node
            }}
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
            <div
              style={{
                position: 'sticky',
                top: 0,
                zIndex: 999,
                background: '#1e293b',
                padding: '4px 8px',
                fontSize: '11px',
                fontFamily: 'JetBrains Mono, monospace',
                color: '#f59e0b',
                borderBottom: '1px solid #334155',
              }}
            >
              COL4: {col4Width}px | pairs-stack: {col4Width <= 1380 ? 'YES' : 'NO'} | triple-stack: {col4Width <= 1180 ? 'YES' : 'NO'}
            </div>
            {/* ── Volumen y estructura de precio ── */}
            <div
              id="panel-volume-row"
              className="indicator-row indicator-row--triple"
              style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 27fr) minmax(0, 30fr) minmax(0, 43fr)', gap: '8px', alignItems: 'stretch' }}
            >
              <div id="panel-volume" className="indicator-panel-shell indicator-panel-shell--compact"><VolumeAnalysisTable /></div>
              <div id="panel-trades" className="indicator-panel-shell indicator-panel-shell--compact"><TradeActivityTable /></div>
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
