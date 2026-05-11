import { useState } from 'react'
import PassiveLevelsTable from './PassiveLevelsTable'
import OrderBookChangesTable from './OrderBookChangesTable'

const BG          = '#111827'
const BG_HEADER   = '#0d1117'
const BORDER      = '#1e293b'
const TEXT_DIM    = '#94a3b8'
const ACTIVE_BG   = '#1e3a5f'
const ACTIVE_FG   = '#60a5fa'
const ACTIVE_BORD = '#3b82f6'

const LS_TAB_KEY = 'rtbflow_dom_panel_tab'  // 'levels' | 'changes'

const TABS = [
  { key: 'levels',  label: 'PASSIVE LEVELS' },
  { key: 'changes', label: 'OB CHANGES'     },
]

export default function DomPanel() {
  const [tab, setTab] = useState(() => {
    const stored = localStorage.getItem(LS_TAB_KEY)
    return TABS.some((t) => t.key === stored) ? stored : 'levels'
  })

  const handleTab = (k) => {
    if (k === tab) return
    setTab(k)
    localStorage.setItem(LS_TAB_KEY, k)
  }

  return (
    <div style={{
      background: BG,
      border: `1px solid ${BORDER}`,
      borderRadius: '6px',
      height: '100%',
      display: 'flex',
      flexDirection: 'column',
      overflow: 'hidden',
    }}>
      {/* Tab switcher arriba */}
      <div style={{
        display: 'flex',
        gap: '0',
        background: BG_HEADER,
        borderBottom: `1px solid ${BORDER}`,
        flexShrink: 0,
      }}>
        {TABS.map((t) => {
          const active = t.key === tab
          return (
            <button
              key={t.key}
              onClick={() => handleTab(t.key)}
              style={{
                flex: 1,
                background:   active ? ACTIVE_BG : 'transparent',
                color:        active ? ACTIVE_FG : TEXT_DIM,
                border:       'none',
                borderBottom: active ? `2px solid ${ACTIVE_BORD}` : '2px solid transparent',
                padding:      '5px 8px',
                fontSize:     '10px',
                fontWeight:   active ? 700 : 500,
                letterSpacing: '0.08em',
                cursor:       'pointer',
                transition:   'all 0.15s ease',
              }}
            >
              {t.label}
            </button>
          )
        })}
      </div>

      {/* Body — el contenedor de la tabla ocupa todo el espacio restante */}
      <div style={{ flex: 1, overflow: 'hidden', minHeight: 0 }}>
        {tab === 'levels'  && <PassiveLevelsTable />}
        {tab === 'changes' && <OrderBookChangesTable />}
      </div>
    </div>
  )
}
