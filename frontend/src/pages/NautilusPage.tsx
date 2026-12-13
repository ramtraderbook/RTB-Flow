import { Component } from 'react'
import NautilusPanel from '../components/nautilus/NautilusPanel'

class NautilusErrorBoundary extends Component<any, any> {
  constructor(props) {
    super(props)
    this.state = { error: null, errorInfo: null }
  }

  static getDerivedStateFromError(error) {
    return { error }
  }

  componentDidCatch(error, errorInfo) {
    this.setState({ errorInfo })
    console.error('[NautilusPage] Render crash captured', error, errorInfo)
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
            Nautilus panel crashed, but the backtest process may still be running.
          </div>
          <div style={{ color: 'var(--color-text-secondary)', marginBottom: 10 }}>
            Reload this page to reattach to the active run. Check the browser console for the captured stack trace.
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

export default function NautilusPage() {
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
      <NautilusErrorBoundary>
        <NautilusPanel />
      </NautilusErrorBoundary>
    </div>
  )
}
