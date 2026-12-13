export default function MarketSection({ c, setCombinator, S, ChipSelect, TF_OPTIONS, MM_OPTIONS , count }: any) {
  return <section className="gen-form-section" aria-label="Dirección y mercado">
    <h2 className="gen-section-title">Dirección y mercado <span className="gen-group-count">{count}</span></h2>
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>DIRECCION</div>
              <div style={{ display: 'flex', gap: 6 }}>
                {['LONG', 'SHORT', 'BOTH'].map((d) => (
                  <label key={d} style={{ display: 'flex', alignItems: 'center', gap: 3, cursor: 'pointer' }}>
                    <input
                      type="radio"
                      name="direction"
                      style={{ accentColor: d === 'LONG' ? '#22c55e' : d === 'SHORT' ? '#ef4444' : '#3b82f6', cursor: 'pointer' }}
                      checked={c.direction === d}
                      onChange={() => setCombinator({ direction: d })}
                    />
                    <span style={{
                      color: c.direction === d
                        ? (d === 'LONG' ? '#4ade80' : d === 'SHORT' ? '#f87171' : '#93c5fd')
                        : '#6b7280',
                      fontSize: 11,
                    }}>
                      {d}
                    </span>
                  </label>
                ))}
              </div>
            </div>
          </div>

          {/* Timeframes */}
          <div style={{ marginBottom: 8 }}>
            <div style={S.label}>TIMEFRAMES</div>
            <ChipSelect
              options={TF_OPTIONS}
              value={c.timeframes}
              onChange={(v) => setCombinator({ timeframes: v })}
              color="#3b82f6"
            />
          </div>

          {/* Market Modes */}
          <div style={{ marginBottom: 8 }}>
            <div style={S.label}>MODOS DE MERCADO</div>
            <ChipSelect
              options={MM_OPTIONS}
              value={c.allowed_market_modes}
              onChange={(v) => setCombinator({ allowed_market_modes: v })}
              color="#a78bfa"
            />
          </div>

  </section>
}
