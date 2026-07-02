import { Component } from 'react'
import type { ErrorInfo, ReactNode } from 'react'

interface ErrorBoundaryProps {
  name?: string
  children?: ReactNode
}

interface ErrorBoundaryState {
  error: Error | null
}

/**
 * ErrorBoundary — muro cortafuego de render.
 *
 * Si un componente hijo lanza durante el render, en vez de tumbar toda la app
 * se muestra un fallback acotado a ese subárbol (ej: una columna del dashboard)
 * y el resto sigue andando. Los error boundaries DEBEN ser class components:
 * React no expone un hook equivalente.
 *
 * Props:
 *   name     — etiqueta del panel/columna para el mensaje de error.
 *   children — el subárbol protegido.
 */
export default class ErrorBoundary extends Component<ErrorBoundaryProps, ErrorBoundaryState> {
  constructor(props: ErrorBoundaryProps) {
    super(props)
    this.state = { error: null }
  }

  static getDerivedStateFromError(error: Error) {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // Log para debug; no romper la operación.
    console.error(`[ErrorBoundary${this.props.name ? ` · ${this.props.name}` : ''}]`, error, info?.componentStack)
  }

  handleRetry = () => this.setState({ error: null })

  render() {
    if (this.state.error) {
      return (
        <div
          className="rounded flex flex-col items-center justify-center h-full w-full font-mono"
          style={{
            background: 'var(--color-panel-alt)',
            border: '1px solid var(--color-negative)',
            padding: 16,
            gap: 8,
            minHeight: 80,
            textAlign: 'center',
          }}
        >
          <span style={{ color: 'var(--color-negative)', fontWeight: 700, fontSize: 12 }}>
            ⚠ Panel{this.props.name ? ` "${this.props.name}"` : ''} falló
          </span>
          <span style={{ color: 'var(--color-text-secondary)', fontSize: 10, maxWidth: 320, wordBreak: 'break-word' }}>
            {this.state.error?.message || 'Error de render'}
          </span>
          <button
            type="button"
            onClick={this.handleRetry}
            style={{
              marginTop: 4,
              color: 'var(--color-text)',
              background: 'transparent',
              border: '1px solid var(--color-border)',
              borderRadius: 4,
              padding: '3px 12px',
              fontSize: 11,
              cursor: 'pointer',
            }}
          >
            Reintentar
          </button>
        </div>
      )
    }

    return this.props.children
  }
}
