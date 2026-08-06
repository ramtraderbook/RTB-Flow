import { Component } from 'react'
import CampaignGovernancePanel from '../components/campaign/CampaignGovernancePanel'
import { redactReservedWindowKeys } from '../components/campaign/reservedWindowGuard'

class CampaignErrorBoundary extends Component<any, any> {
  constructor(props) {
    super(props)
    this.state = { error: null, errorInfo: null }
  }

  static getDerivedStateFromError(error) {
    return { error }
  }

  componentDidCatch(error, errorInfo) {
    this.setState({ errorInfo })
    console.error('[CampaignPage] Render crash captured', error, errorInfo)
  }

  render() {
    if (this.state.error) {
      // `error.message` can originate from a thrown fetch/parse failure that
      // echoes server-composed text — routed through `redactReservedWindowKeys`
      // before rendering, same defense-in-depth as every other server-provided
      // payload in this feature (Judgment Day round 2 finding B).
      const rawMessage = String(this.state.error?.message || this.state.error)
      const { value: guardedMessage, redacted } = redactReservedWindowKeys(rawMessage)
      return (
        <div
          className="bg-panel"
          style={{
            border: '1px solid #7f1d1d',
            borderRadius: 8,
            color: '#e5e7eb',
            fontFamily: 'monospace',
            fontSize: 12,
            padding: 16,
          }}
        >
          <div style={{ color: '#f87171', fontWeight: 'bold', marginBottom: 8 }}>
            El panel de gobierno de campañas falló al renderizar.
          </div>
          <div style={{ color: '#9ca3af', marginBottom: 10 }}>
            Esta es una vista de solo lectura — nada del backend se vio afectado. Recargue la
            página. Revise la consola del navegador para ver el stack trace capturado.
          </div>
          {redacted && (
            <div role="alert" style={{ color: '#fca5a5', fontWeight: 'bold', marginBottom: 6 }}>
              Se ocultó una clave reservada de la ventana OOS embebida en este mensaje de error —
              nunca debería aparecer aquí; repórtelo como un bug.
            </div>
          )}
          <pre style={{ whiteSpace: 'pre-wrap', color: '#fca5a5', margin: 0 }}>{guardedMessage}</pre>
        </div>
      )
    }

    return this.props.children
  }
}

export default function CampaignPage() {
  return (
    <div
      style={{
        height: '100%',
        overflowY: 'auto',
        padding: '8px',
        display: 'flex',
        flexDirection: 'column',
        gap: '8px',
      }}
    >
      <CampaignErrorBoundary>
        <CampaignGovernancePanel />
      </CampaignErrorBoundary>
    </div>
  )
}
