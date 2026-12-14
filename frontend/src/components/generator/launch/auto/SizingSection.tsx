import DecimalInput from '../DecimalInput'
import HelpPopover from '../../HelpPopover'
import MinNotionalWarning from './MinNotionalWarning'

export default function SizingSection({ c, setCombinator, S , count, config }: any) {
  return <section className="gen-form-section" aria-label="Tamaño de posición">
    <h2 className="gen-section-title">Tamaño de posición <span className="gen-group-count">{count}</span></h2>
    {config && <MinNotionalWarning config={config} />}
          {/* Position Sizing */}
          <div style={S.section}>POSITION SIZING</div>
          <div style={{ marginBottom: 8 }}>
            <div style={S.label}>MODO</div>
            <div style={{ display: 'flex', gap: 6 }}>
              {[
                { value: 'convergence', label: 'Convergencia (% capital)' },
                { value: 'fixed_usd', label: 'Monto fijo (USD)' },
              ].map((opt) => (
                <label key={opt.value} style={{ display: 'flex', alignItems: 'center', gap: 4, cursor: 'pointer' }}>
                  <input
                    type="radio"
                    name="sizing_mode_auto"
                    style={{ accentColor: '#3b82f6', cursor: 'pointer' }}
                    checked={c.sizing_mode === opt.value}
                    onChange={() => setCombinator({ sizing_mode: opt.value })}
                  />
                  <span style={{ color: c.sizing_mode === opt.value ? '#93c5fd' : '#6b7280', fontSize: 11 }}>
                    {opt.label}
                  </span>
                </label>
              ))}
            </div>
          </div>

          {c.sizing_mode === 'convergence' && (
            <div style={S.row}>
              <div style={S.col}>
                <div style={S.label}>BASE %</div>
                <DecimalInput aria-label="Base posición AUTO"  step={0.1} min={0.1} style={S.input}
                  value={c.base_pct}
                  onChange={(e) => setCombinator({ base_pct: +e.target.value })} />
              </div>
              <div style={S.col}>
                <div style={S.label}>+% EXTRA OPC</div>
                <DecimalInput aria-label="Extra opcional AUTO"  step={0.05} min={0} style={S.input}
                  value={c.per_extra_optional}
                  onChange={(e) => setCombinator({ per_extra_optional: +e.target.value })} />
              </div>
              <div style={S.col}>
                <div style={S.label}>MAX %</div>
                <DecimalInput aria-label="Máximo posición AUTO"  step={0.5} min={0.1} style={S.input}
                  value={c.max_pct}
                  onChange={(e) => setCombinator({ max_pct: +e.target.value })} />
              </div>
            </div>
          )}

          {c.sizing_mode === 'fixed_usd' && (
            <div style={S.row}>
              <div style={{ ...S.col, maxWidth: 140 }}>
                <div style={S.label}>MONTO FIJO (USDT) <HelpPopover label="Ayuda: Monto fijo AUTO"><span style={{ color: '#6b7280', fontSize: 11 }}>Monto fijo por operación independiente del capital total</span></HelpPopover></div>
                <DecimalInput aria-label="Monto fijo AUTO"  step={10} min={1} style={S.input}
                  value={c.fixed_usd_amount}
                  onChange={(e) => setCombinator({ fixed_usd_amount: +e.target.value })} />
              </div>
            </div>
          )}

  </section>
}
