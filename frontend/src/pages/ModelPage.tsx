import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import '../components/model/modelPage.css'
import useModelData from '../components/model/useModelData'
import ModelLiveTab from '../components/model/ModelLiveTab'
import ModelDecisionsTab from '../components/model/ModelDecisionsTab'
import ModelOperationTab from '../components/model/ModelOperationTab'
import ModelResultsTab from '../components/model/ModelResultsTab'
import { formatUtcDateTime } from '../components/model/modelFormat'

const TABS = [
  { key: 'envivo', label: 'En vivo', to: '/modelo' },
  { key: 'decisiones', label: 'Decisiones', to: '/modelo?tab=decisiones' },
  { key: 'operacion', label: 'Operación', to: '/modelo?tab=operacion' },
  { key: 'resultados', label: 'Resultados', to: '/modelo?tab=resultados' },
]

export default function ModelPage() {
  const [params, setParams] = useSearchParams()
  const requested = params.get('tab') || 'envivo'
  const activeTab = TABS.some((t) => t.key === requested) ? requested : 'envivo'
  const state = useModelData()
  const [selectedTs, setSelectedTs] = useState<string | null>(null)
  const hours = state.history?.data?.hours || []
  const selectedIndex = useMemo(() => {
    if (hours.length === 0) return -1
    if (selectedTs) {
      const idx = hours.findIndex((h) => h.hour_ts === selectedTs)
      if (idx >= 0) return idx
    }
    return hours.length - 1
  }, [hours, selectedTs])
  const selectedHour = selectedIndex >= 0 ? hours[selectedIndex] : null
  const onSelect = (index: number) => {
    if (index < 0 || index >= hours.length) return
    const h = hours[index]
    if (hours.length > 0 && index === hours.length - 1) setSelectedTs(null)
    else setSelectedTs(h.hour_ts)
  }

  const scoreData = state.score?.data
  const latestStamp = scoreData?.hour_ts || state.history?.data?.latest_hour_ts || null

  const setTab = (key: string) => {
    const tab = TABS.find((t) => t.key === key)
    if (!tab) return
    if (key === 'envivo') setParams({})
    else setParams({ tab: key })
  }

  return (
    <div className="mp-root" data-testid="model-page">
      <a className="mp-skip-link" href="#modelo-contenido">Saltar al contenido</a>
      <div className="mp-shell">
        <header className="mp-topbar">
          <div className="mp-brand">
            Modelo multifactor <span>BTCUSDT perp</span>
          </div>
          <nav className="mp-tabs" aria-label="Secciones del modelo">
            {TABS.map((tab) => (
              <Link
                key={tab.key}
                to={tab.to}
                aria-current={activeTab === tab.key ? 'page' : undefined}
                onClick={(evt) => {
                  evt.preventDefault()
                  setTab(tab.key)
                }}
              >
                {tab.label}
              </Link>
            ))}
          </nav>
          <div className="mp-modes" role="group" aria-label="Modo de operación">
            <span className="mp-modes-label" aria-hidden="true">Modo</span>
            <button type="button" className="mp-mode-btn" aria-pressed="true">Informativo</button>
            <button type="button" className="mp-mode-btn" disabled aria-describedby="mp-mode-note">
              Paper <span className="mp-mode-tag">sin habilitar</span>
            </button>
            <button type="button" className="mp-mode-btn" disabled aria-describedby="mp-mode-note">
              Real <span className="mp-mode-tag">sin habilitar</span>
            </button>
          </div>
        </header>

        <div className="mp-meta-bar">
          <div className="mp-labels">
            <span className="mp-label-chip mp-strong">Modelo btc_multi_signal v1 · investigación</span>
            <span className="mp-label-chip">Informativo · no opera</span>
            <span className="mp-label-chip">Simulado</span>
          </div>
          <span className="mp-now-stamp">
            Última lectura: {latestStamp ? formatUtcDateTime(latestStamp, { withYear: true }) : 'sin lectura'}
          </span>
        </div>

        <main id="modelo-contenido">
          {activeTab === 'envivo' && (
            <ModelLiveTab
              state={state}
              hours={hours}
              selectedIndex={selectedIndex}
              onSelect={onSelect}
              selectedHour={selectedHour}
            />
          )}
          {activeTab === 'decisiones' && (
            <ModelDecisionsTab
              state={state}
              hours={hours}
              selectedIndex={selectedIndex}
              onSelect={onSelect}
              selectedHour={selectedHour}
            />
          )}
          {activeTab === 'operacion' && (
            <ModelOperationTab
              state={state}
              hours={hours}
              selectedIndex={selectedIndex}
              onSelect={onSelect}
              selectedHour={selectedHour}
            />
          )}
          {activeTab === 'resultados' && <ModelResultsTab state={state} />}
        </main>

        <footer className="mp-footer">
          <p className="mp-tiny" id="mp-mode-note">
            Modo Informativo: el modelo solo informa, nunca envía órdenes. Paper y Real están sin habilitar.
            Las operaciones y posiciones que se muestran son simuladas.
          </p>
          <p className="mp-tiny">
            Fuente: servicio local loopback 8003 · lecturas /api/hourly-flow/model-score, /model-history?hours=168,
            /model-trades y /model-results · números con formato europeo, horas UTC · no es consejo financiero.
          </p>
        </footer>
      </div>
    </div>
  )
}
