
export default function WindowSection({ config, setConfig, dataRange, report, S }: { config: any; setConfig: any; dataRange: any; report: any; S: Record<string, any> }) {
  return <section className="gen-form-section" aria-label="03 / Ventana">
    <p className="gen-section-eyebrow">03 / Ventana</p>
    <h2 className="gen-section-title">Ventana de investigación</h2>
      <div style={S.section}>RANGO DE BACKTEST</div>
      <div style={S.row}>
        <div style={S.col}>
          <label id="llm-window-fecha-desde-label" style={S.label}>FECHA DESDE</label>
          <input aria-labelledby="llm-window-fecha-desde-label"
            type="date"
            style={S.input}
            aria-label="Fecha desde LLM"
            value={config.date_from}
            min={dataRange?.min_date || undefined}
            max={dataRange?.max_date || undefined}
            onChange={(e) => setConfig({ date_from: e.target.value })}
          />
          <output className="gen-iso-date">{config.date_from}</output>
        </div>
        <div style={S.col}>
          <label id="llm-window-fecha-hasta-label" style={S.label}>FECHA HASTA</label>
          <input aria-labelledby="llm-window-fecha-hasta-label"
            type="date"
            style={S.input}
            aria-label="Fecha hasta LLM"
            value={config.date_to}
            min={dataRange?.min_date || undefined}
            max={dataRange?.max_date || undefined}
            onChange={(e) => setConfig({ date_to: e.target.value })}
          />
          <output className="gen-iso-date">{config.date_to}</output>
        </div>
      </div>
      {dataRange?.min_date && (
        <div style={{ color: 'var(--secondary)', fontSize: 11, marginBottom: 8, marginTop: -4 }}>
          Data disponible: {dataRange.min_date} a {dataRange.max_date} ({dataRange.available_days} días)
        </div>
      )}

    {report?.design_window && report?.holdout_window ? <div className="gen-window-bar">
      <div><b>Diseño · Cribado</b><p>{report.design_window.date_from} → {report.design_window.date_to}</p></div>
      <div><b>Holdout · Replay</b><p>{report.holdout_window.date_from} → {report.holdout_window.date_to}</p></div>
    </div> : <div className="gen-window-neutral">Se calcula en la revisión previa</div>}
  </section>
}
