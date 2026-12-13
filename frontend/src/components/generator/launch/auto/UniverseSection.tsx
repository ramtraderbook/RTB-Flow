export default function UniverseSection({ c, setCombinator, handleModuleToggle, hasRequiredModules, S , count }: any) {
  return <section className="gen-form-section" aria-label="Universo de indicadores">
    <h2 className="gen-section-title">Universo de indicadores <span className="gen-group-count">{count}</span></h2>
          {/* Módulos */}
          <div style={S.section}>MODULOS</div>
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 12, marginBottom: 8 }}>
            {[
              { id: 'orderflow', label: 'Order Flow' },
              { id: 'depth', label: 'Depth' },
              { id: 'general', label: 'General' },
            ].map(({ id, label }) => (
              <label key={id} style={S.checkRow}>
                <input
                  type="checkbox"
                  style={S.checkBox}
                  checked={c.modules.includes(id)}
                  onChange={() => handleModuleToggle(id)}
                />
                <span style={{ color: c.modules.includes(id) ? '#e5e7eb' : '#6b7280' }}>{label}</span>
              </label>
            ))}
          </div>
          {/* Warning si no hay módulos con indicadores required */}
          {!hasRequiredModules && (
            <div style={{
              background: '#451a03',
              border: '1px solid #f59e0b',
              borderRadius: 4,
              padding: '5px 8px',
              fontSize: 11,
              color: '#fbbf24',
              marginBottom: 8,
            }}>
              ⚠ Selecciona al menos General o Order Flow — sin módulos con indicadores required no se pueden generar estrategias.
            </div>
          )}
          {/* Info: General solo — menos señales pero funciona */}
          {c.modules.includes('general') && !c.modules.includes('orderflow') && (
            <div style={{
              background: '#0f172a',
              border: '1px solid #1e3a5f',
              borderRadius: 4,
              padding: '5px 8px',
              fontSize: 11,
              color: '#60a5fa',
              marginBottom: 8,
            }}>
              ℹ Solo General activo — triggers disponibles: VWAP tap, Volume Profile, breakouts de niveles, OI flush, volumen inusual. Las señales son menos frecuentes que con Order Flow. Aumenta el rango de fechas si obtenés pocos trades.
            </div>
          )}

          {/* Num indicadores + Dirección */}
          <div style={S.row}>
            <div style={S.col}>
              <div style={S.label}>INDICADORES (min / max)</div>
              <div style={{ display: 'flex', gap: 4 }}>
                <input aria-label="Indicadores mínimos AUTO"
                  type="number"
                  min={1} max={5}
                  style={{ ...S.input, width: 54 }}
                  value={c.num_indicators[0]}
                  onChange={(e) => {
                    const v = +e.target.value
                    setCombinator({ num_indicators: [v, Math.max(v, c.num_indicators[1])] })
                  }}
                />
                <input aria-label="Indicadores máximos AUTO"
                  type="number"
                  min={1} max={6}
                  style={{ ...S.input, width: 54 }}
                  value={c.num_indicators[1]}
                  onChange={(e) => {
                    const v = +e.target.value
                    setCombinator({ num_indicators: [Math.min(c.num_indicators[0], v), v] })
                  }}
                />
              </div>
            </div>
          </div>
  </section>
}
