import { clampRangePair } from '../../../../utils/rangeHelpers'
export default function ExitsSection({ c, setCombinator, S, Toggle }: any) {
  return <section className="gen-form-section gen-row-span-2" aria-label="Salidas">
    <h2 className="gen-section-title">Salidas</h2>
          {/* SL Range */}
          <div style={S.section}>STOP LOSS</div>
          <div className="gen-field-row" style={S.row}>
            <div style={S.col}>
              <div style={S.label}>SL MIN %</div>
              <input aria-label="SL mínimo AUTO"
                type="number"
                step={0.1}
                style={S.input}
                value={c.sl_range[0]}
                onChange={(e) => setCombinator({ sl_range: clampRangePair(c.sl_range, 0, +e.target.value) })}
              />
            </div>
            <div style={S.col}>
              <div style={S.label}>SL MAX %</div>
              <input aria-label="SL máximo AUTO"
                type="number"
                step={0.1}
                style={S.input}
                value={c.sl_range[1]}
                onChange={(e) => setCombinator({ sl_range: clampRangePair(c.sl_range, 1, +e.target.value) })}
              />
            </div>
            <div style={{ ...S.col, maxWidth: 70 }}>
              <div style={S.label}>PASO</div>
              <input aria-label="Paso SL AUTO"
                type="number"
                step={0.05}
                style={S.input}
                value={c.sl_step}
                onChange={(e) => setCombinator({ sl_step: +e.target.value })}
              />
            </div>
          </div>

          {/* TP */}
          <div style={S.section}>TAKE PROFIT</div>
          <div style={{ marginBottom: 8 }}>
            <div style={S.label}>TIPO</div>
            <select aria-label="Tipo de take profit AUTO"
              style={{ ...S.select, width: 'auto' }}
              value={c.tp_type}
              onChange={(e) => setCombinator({ tp_type: e.target.value })}
            >
              <option value="rr_ratio">R:R Ratio (recomendado)</option>
              <option value="fixed_pct">Fixed %</option>
            </select>
          </div>
          <div className="gen-field-row" style={S.row}>
            <div style={S.col}>
              <div style={S.label}>TP1 MIN / MAX</div>
              <div style={{ display: 'flex', gap: 4 }}>
                <input aria-label="TP1 mínimo AUTO" type="number" step={0.1} style={{ ...S.input, width: 60 }}
                  value={c.tp1_range[0]}
                  onChange={(e) => setCombinator({ tp1_range: clampRangePair(c.tp1_range, 0, +e.target.value) })} />
                <input aria-label="TP1 máximo AUTO" type="number" step={0.1} style={{ ...S.input, width: 60 }}
                  value={c.tp1_range[1]}
                  onChange={(e) => setCombinator({ tp1_range: clampRangePair(c.tp1_range, 1, +e.target.value) })} />
              </div>
            </div>
            <div style={S.col}>
              <div style={S.label}>TP2 MIN / MAX</div>
              <div style={{ display: 'flex', gap: 4 }}>
                <input aria-label="TP2 mínimo AUTO" type="number" step={0.1} style={{ ...S.input, width: 60 }}
                  value={c.tp2_range[0]}
                  onChange={(e) => setCombinator({ tp2_range: clampRangePair(c.tp2_range, 0, +e.target.value) })} />
                <input aria-label="TP2 máximo AUTO" type="number" step={0.1} style={{ ...S.input, width: 60 }}
                  value={c.tp2_range[1]}
                  onChange={(e) => setCombinator({ tp2_range: clampRangePair(c.tp2_range, 1, +e.target.value) })} />
              </div>
            </div>
          </div>

          {/* Max hold + Trailing */}
          <div style={S.section}>GESTION DE POSICION</div>
          <div className="gen-field-row" style={S.row}>
            <div style={S.col}>
              <div style={S.label}>MAX HOLD (seg min / max)</div>
              <div style={{ display: 'flex', gap: 4 }}>
                <input aria-label="Max hold mínimo AUTO" type="number" step={60} style={{ ...S.input, width: 70 }}
                  value={c.max_hold_range[0]}
                  onChange={(e) => setCombinator({ max_hold_range: clampRangePair(c.max_hold_range, 0, +e.target.value) })} />
                <input aria-label="Max hold máximo AUTO" type="number" step={60} style={{ ...S.input, width: 70 }}
                  value={c.max_hold_range[1]}
                  onChange={(e) => setCombinator({ max_hold_range: clampRangePair(c.max_hold_range, 1, +e.target.value) })} />
              </div>
            </div>
          </div>
          <div className="gen-trailing-row" style={{ display: 'flex', flexWrap: 'wrap', alignItems: 'center', gap: 6, marginBottom: 4, maxWidth: '100%', minWidth: 0 }}>
            <Toggle value={c.trailing_enabled} onChange={(v) => setCombinator({ trailing_enabled: v })} />
            <span style={{ color: c.trailing_enabled ? '#e5e7eb' : '#A7B3D0', fontSize: 11 }}>
              Trailing Stop
            </span>
            {c.trailing_enabled && (
              <select aria-label="Tipo de trailing AUTO" style={{ ...S.select, width: 'auto', maxWidth: '100%', minWidth: 0, flex: '1 1 10rem' }}
                value={c.trailing_type}
                onChange={(e) => setCombinator({ trailing_type: e.target.value })}>
                <option value="structure">Structure (VPOC/swing)</option>
                <option value="percentage">Percentage</option>
                <option value="breakeven">Breakeven</option>
              </select>
            )}
          </div>

  </section>
}
