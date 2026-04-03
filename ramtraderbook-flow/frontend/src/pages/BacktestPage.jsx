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
