export default function GenerationSection({ c, setCombinator, S , count }: any) {
  return <section className="gen-form-section" aria-label="Generación">
    <h2 className="gen-section-title">Generación <span className="gen-group-count">{count}</span></h2>
          {/* Max estrategias + Modo */}
          <div style={S.section}>GENERACION</div>
          <div style={S.row}>
            <div style={{ ...S.col, maxWidth: 120 }}>
              <div style={S.label}>MAX ESTRATEGIAS</div>
              <input aria-label="Máximo estrategias AUTO" type="number" step={10} style={S.input}
                value={c.max_strategies}
                onChange={(e) => setCombinator({ max_strategies: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MODO</div>
              <div>Cribado Nautilus (precise)</div>
            </div>
          </div>
  </section>
}
