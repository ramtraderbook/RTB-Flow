import { Component } from 'react'
import SetupProbabilityPanel from '../components/setupProbability/SetupProbabilityPanel'

class SetupProbabilityErrorBoundary extends Component<any, any> {
  constructor(props) {
    super(props)
    this.state = { error: null, errorInfo: null }
  }

  static getDerivedStateFromError(error) {
    return { error }
  }

  componentDidCatch(error, errorInfo) {
    this.setState({ errorInfo })
    console.error('[SetupProbabilityPage] Render crash captured', error, errorInfo)
  }

  render() {
    if (this.state.error) {
      return (
        <div
          className="bg-panel"
          style={{
            border: '1px solid #7f1d1d',
            borderRadius: 8,
            color: 'var(--color-text)',
            fontFamily: 'monospace',
            fontSize: 12,
            padding: 16,
          }}
        >
          <div style={{ color: '#f87171', fontWeight: 'bold', marginBottom: 8 }}>
            El panel de Setup Probability Engine falló, pero un build en curso puede seguir corriendo.
          </div>
          <div style={{ color: 'var(--color-text-secondary)', marginBottom: 10 }}>
            Recargue la página — un build job en curso sigue en el servidor y el panel se reconecta a
            él al montar (el job_id activo se guarda localmente). Si el backend se reinició, el job en
            memoria se perdió y se avisará para volver a ejecutar. Revise la consola del navegador para
            ver el stack trace capturado.
          </div>
          <pre style={{ whiteSpace: 'pre-wrap', color: '#fca5a5', margin: 0 }}>
            {String(this.state.error?.message || this.state.error)}
          </pre>
        </div>
      )
    }

    return this.props.children
  }
}

export default function SetupProbabilityPage() {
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
      <SetupProbabilityErrorBoundary>
        <SetupProbabilityPanel />
      </SetupProbabilityErrorBoundary>
    </div>
  )
}
