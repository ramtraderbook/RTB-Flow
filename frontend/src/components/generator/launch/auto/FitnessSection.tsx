import { ScreeningGateControls } from '../../LaunchReadiness'
export default function FitnessSection({ config, setConfig, S, showAdvanced, setShowAdvanced }: any) {
  return <section className="gen-form-section" aria-label="Filtros de fitness">
    <h2 className="gen-section-title">Filtros de fitness</h2>
      {/* Advanced filters accordion */}
      <button
        style={{
          background: 'transparent',
          border: 'none',
          color: '#A7B3D0',
          fontFamily: 'monospace',
          fontSize: 11,
          cursor: 'pointer',
          padding: '4px 0',
          display: 'flex',
          alignItems: 'center',
          gap: 4,
          width: '100%',
          textAlign: 'left',
          marginTop: 4,
        }}
        onClick={() => setShowAdvanced((v) => !v)}
      >
        <span>{showAdvanced ? '▾' : '▸'}</span>
        <span>FILTROS DE FITNESS {showAdvanced ? '' : '(expandir)'}</span>
      </button>

      {showAdvanced && (
        <div style={{ marginTop: 4 }}>
          <ScreeningGateControls />
          <div className="gen-field-row" style={S.row}>
            <div style={S.col}>
              <div style={S.label}>MIN PF</div>
              <input aria-label="PF mínimo AUTO" type="number" step={0.1} style={S.input}
                value={config.min_profit_factor}
                onChange={(e) => setConfig({ min_profit_factor: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MAX DD %</div>
              <input aria-label="Drawdown máximo AUTO" type="number" step={1} style={S.input}
                value={config.max_drawdown_pct}
                onChange={(e) => setConfig({ max_drawdown_pct: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MIN TRADES</div>
              <input aria-label="Trades mínimos AUTO" type="number" step={5} style={S.input}
                value={config.min_trades}
                onChange={(e) => setConfig({ min_trades: +e.target.value })} />
            </div>
          </div>
          <div className="gen-field-row" style={S.row}>
            <div style={S.col}>
              <div style={S.label}>MIN WR %</div>
              <input aria-label="Win rate mínimo AUTO" type="number" step={1} style={S.input}
                value={config.min_win_rate}
                onChange={(e) => setConfig({ min_win_rate: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MAX CONSEC</div>
              <input aria-label="Pérdidas consecutivas máximas AUTO" type="number" style={S.input}
                value={config.max_consecutive_losses}
                onChange={(e) => setConfig({ max_consecutive_losses: +e.target.value })} />
            </div>
            <div style={S.col}>
              <div style={S.label}>MAX STAG %</div>
              <input aria-label="Estancamiento máximo AUTO" type="number" step={5} style={S.input}
                value={config.max_stagnation_pct}
                onChange={(e) => setConfig({ max_stagnation_pct: +e.target.value })} />
            </div>
          </div>
          <div className="gen-field-row" style={S.row}>
            <div style={S.col}>
              <label><input type="checkbox" aria-label="Activar filtro de PnL promedio AUTO"
                checked={config.min_avg_trade_pnl_enabled !== false}
                onChange={(e) => setConfig({ min_avg_trade_pnl_enabled: e.target.checked })} /> MIN AVG PNL $</label>
              <input type="number" step={0.1} style={S.input}
                aria-label="PnL promedio mínimo AUTO"
                disabled={config.min_avg_trade_pnl_enabled === false}
                value={config.min_avg_trade_pnl}
                onChange={(e) => setConfig({ min_avg_trade_pnl: +e.target.value })} />
            </div>
          </div>
          <div className="gen-field-row" style={S.row}>
            <div style={{ ...S.col, maxWidth: 120 }}>
              <div style={S.label}>TAKER FEE (dec)</div>
              <input aria-label="Taker fee AUTO" type="number" step={0.00001} style={S.input}
                value={config.taker_fee}
                onChange={(e) => setConfig({ taker_fee: +e.target.value })} />
            </div>
            <div style={{ ...S.col, maxWidth: 120 }}>
              <div style={S.label}>MAKER FEE (dec)</div>
              <input aria-label="Maker fee AUTO" type="number" step={0.00001} style={S.input}
                value={config.maker_fee}
                onChange={(e) => setConfig({ maker_fee: +e.target.value })} />
            </div>
          </div>
        </div>
      )}
  </section>
}
