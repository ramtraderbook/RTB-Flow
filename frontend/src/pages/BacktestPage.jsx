import { Link } from 'react-router-dom'
import BacktestPanel from '../components/BacktestPanel'

export default function BacktestPage() {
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
      {/* Deprecación: el backtester canónico es el motor Nautilus (/nautilus). */}
      <div
        className="font-mono"
        style={{
          background: 'rgba(245,158,11,0.08)',
          border: '1px solid var(--color-warning)',
          borderRadius: 8,
          padding: '10px 14px',
          color: 'var(--color-text)',
          fontSize: 12,
          display: 'flex',
          alignItems: 'center',
          gap: 10,
          flexWrap: 'wrap',
        }}
      >
        <span style={{ color: 'var(--color-warning)', fontWeight: 700 }}>⚠ DEPRECADO</span>
        <span style={{ color: 'var(--color-text-secondary)' }}>
          Este es el backtester Legacy. El motor canónico (fiel a paper/real) es Nautilus.
        </span>
        <Link
          to="/nautilus"
          style={{
            marginLeft: 'auto',
            color: 'var(--color-warning)',
            border: '1px solid var(--color-warning)',
            borderRadius: 4,
            padding: '3px 10px',
            textDecoration: 'none',
            fontWeight: 600,
          }}
        >
          Ir al backtester Nautilus →
        </Link>
      </div>

      <BacktestPanel />

      {/* Análisis de Sensibilidad — próximo paso */}
      <div
        style={{
          background: '#111827',
          border: '1px dashed #1f2937',
          borderRadius: 8,
          padding: '20px 16px',
          fontFamily: 'monospace',
          color: '#374151',
          textAlign: 'center',
        }}
      >
        <div style={{ fontSize: 18, marginBottom: 6 }}>📊</div>
        <div style={{ fontSize: 13, fontWeight: 'bold', marginBottom: 4 }}>
          Análisis de Sensibilidad
        </div>
        <div style={{ fontSize: 11 }}>
          Variación paramétrica de SL/TP, leverage y convergence score — próximamente
        </div>
      </div>

      {/* Análisis de Robustez — próximo paso */}
      <div
        style={{
          background: '#111827',
          border: '1px dashed #1f2937',
          borderRadius: 8,
          padding: '20px 16px',
          fontFamily: 'monospace',
          color: '#374151',
          textAlign: 'center',
        }}
      >
        <div style={{ fontSize: 18, marginBottom: 6 }}>🔬</div>
        <div style={{ fontSize: 13, fontWeight: 'bold', marginBottom: 4 }}>
          Análisis de Robustez
        </div>
        <div style={{ fontSize: 11 }}>
          Walk-forward, Monte Carlo, out-of-sample validation — próximamente
        </div>
      </div>
    </div>
  )
}
