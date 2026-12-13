import DecimalInput from '../DecimalInput'
export default function BacktestSection({ config, setConfig, S , count }: any) {
  return <section className="gen-form-section" aria-label="Backtest y capital">
    <h2 className="gen-section-title">Backtest y capital <span className="gen-group-count">{count}</span></h2>
      <div style={S.row}>
        <div style={S.col}>
          <div style={S.label}>FECHA DESDE</div>
          <input aria-label="Fecha desde AUTO" type="date" style={S.input}
            value={config.date_from}
            onChange={(e) => setConfig({ date_from: e.target.value })} /><span className="gen-iso-date">{config.date_from}</span>
        </div>
        <div style={S.col}>
          <div style={S.label}>FECHA HASTA</div>
          <input aria-label="Fecha hasta AUTO" type="date" style={S.input}
            value={config.date_to}
            onChange={(e) => setConfig({ date_to: e.target.value })} /><span className="gen-iso-date">{config.date_to}</span>
        </div>
      </div>
      <div style={S.row}>
        <div style={{ ...S.col, maxWidth: 100 }}>
          <div style={S.label}>CAPITAL USDT</div>
          <DecimalInput aria-label="Capital AUTO"  style={S.input}
            value={config.initial_capital}
            onChange={(e) => setConfig({ initial_capital: +e.target.value })} />
        </div>
        <div style={{ ...S.col, maxWidth: 80 }}>
          <div style={S.label}>LEVERAGE</div>
          <input aria-label="Apalancamiento AUTO" type="number" min={1} max={50} style={S.input}
            value={config.leverage}
            onChange={(e) => setConfig({ leverage: +e.target.value })} />
        </div>
        <div style={{ ...S.col, maxWidth: 80 }}>
          <div style={S.label}>SLIPPAGE %</div>
          <DecimalInput aria-label="Slippage AUTO"  step={0.001} style={S.input}
            value={config.slippage_pct}
            onChange={(e) => setConfig({ slippage_pct: +e.target.value })} />
        </div>
      </div>

  </section>
}
