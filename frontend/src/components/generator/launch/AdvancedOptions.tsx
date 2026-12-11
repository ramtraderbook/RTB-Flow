import { supportsLLMCritic } from '../../../hooks/useGenerator'
import { ScreeningGateControls } from '../LaunchReadiness'

export default function AdvancedOptions({ llm, setLLMConfig, config, setConfig, S, handleModule, ARCHETYPE_OPTIONS, archetypeIsActive, handleArchetype, exitRange, exitConstraints, setExitConstraints, setExitRangeValue, applyRecommendedLLMDefaults, SoundNotificationControl, LLM_MODULE_OPTIONS }: any) {
  return <details className="gen-form-section gen-advanced gen-span-all"><summary>Opciones avanzadas</summary>
    <div className="gen-advanced-grid">
    <section className="gen-advanced-group">
    <h3>Funciones experimentales</h3>
        {llm.launch_lane !== 'classic' && <label style={S.checkRow}>
          <input type="checkbox" style={S.checkBox} checked={llm.features?.system_prompt_v2_v1 === true}
            onChange={(e) => setLLMConfig({ features: { ...llm.features, system_prompt_v2_v1: e.target.checked } })} /> Prompt de sistema v2 (sin claims de rentabilidad)
        </label>}
        {llm.launch_lane === 'classic' && <div style={{ marginTop: 8 }}>
          {([
            ['exploration_progress_v1', 'Progreso exploratorio'],
            ['memory_evidence_tiers_v1', 'Memoria por evidencia'],
            ['hypothesis_planner_v1', 'Planificador de hipótesis'],
            ['structured_strategy_draft_v1', 'Borrador estructurado'],
            ['hypothesis_critic_v1', 'Crítico causal'],
            ['research_record_v1', 'Registro de investigación'],
            ['quality_dashboard_v1', 'Panel de calidad'],
            ['system_prompt_v2_v1', 'Prompt de sistema v2 (sin claims de rentabilidad)'],
          ] as const).map(([key, label]) => <label key={key} style={S.checkRow}>
            <input type="checkbox" style={S.checkBox} checked={llm.features?.[key] === true}
              onChange={(e) => setLLMConfig({
                features: { ...llm.features, [key]: e.target.checked },
                // Apagar una dependencia limpia la opción que habilitaba: no se reactiva sola.
                ...(!e.target.checked && key === 'structured_strategy_draft_v1' ? { planner_mode: 'separate' as const } : {}),
                ...(!e.target.checked && key === 'hypothesis_critic_v1' ? { critic_llm: false } : {}),
              })} /> {label}
          </label>)}
        </div>}
    </section>
    <section className="gen-advanced-group">
    <h3 className="gen-capitalize">planner y crítico</h3>
{llm.launch_lane === 'classic' && <div>          {llm.features?.hypothesis_planner_v1 && <div style={{ color: '#9ca3af', marginTop: 4 }}>
            <label htmlFor="planner-mode">Modo del planificador</label>{' '}
              <select id="planner-mode" style={S.select} aria-describedby="planner-mode-hint" value={llm.planner_mode === 'embedded' && llm.features?.structured_strategy_draft_v1 ? 'embedded' : 'separate'}
                onChange={(e) => setLLMConfig({ planner_mode: e.target.value as 'separate' | 'embedded' })}>
                <option value="separate">separate (una llamada adicional)</option>
                <option value="embedded" disabled={!llm.features?.structured_strategy_draft_v1}>embedded (misma llamada; requiere Borrador estructurado)</option>
              </select>
            {!llm.features?.structured_strategy_draft_v1 && <div id="planner-mode-hint">embedded requiere activar «Borrador estructurado».</div>}
            <div>Planificador: {llm.planner_mode === 'embedded' && llm.features?.structured_strategy_draft_v1 ? 'embedded (ficha y estrategia en una sola respuesta)' : 'separate (una llamada adicional, incluida en el presupuesto)'}.</div>
          </div>}
          {llm.features?.hypothesis_critic_v1 && <label style={S.checkRow}>
            <input type="checkbox" style={S.checkBox} checked={llm.critic_llm === true && supportsLLMCritic(llm.provider)}
              disabled={!supportsLLMCritic(llm.provider)}
              onChange={(e) => setLLMConfig({ critic_llm: e.target.checked })} /> Crítico LLM consultivo (OpenAI o Anthropic directo; una llamada más por iteración, nunca bloquea)
          </label>}
  </div>}
    </section>
    <section className="gen-advanced-group">
    <h3>Memoria y arquetipos</h3>
      {/* Arquetipos habilitados */}
      <div style={{ marginBottom: 8 }}>
        <div style={S.label}>ARQUETIPOS HABILITADOS</div>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}
          title="Restringe el round-robin a un subset de arquetipos. Si seleccionás 1, el loop genera solo ese arquetipo. Si dejás todos activos (default), rota entre los 4. Los arquetipos sin candidatos en el catálogo filtrado se excluyen automáticamente.">
          {ARCHETYPE_OPTIONS.map(({ value, label }) => (
            <button
              key={value}
              type="button"
              style={S.chip(archetypeIsActive(value), '#fb923c')}
              onClick={() => handleArchetype(value)}
            >
              {label}
            </button>
          ))}
        </div>
        <div style={{ color: '#A7B3D0', fontSize: 10, marginTop: 2 }}>
          {Array.isArray(llm.enabled_archetypes) && llm.enabled_archetypes.length > 0
            ? `Round-robin restringido a ${llm.enabled_archetypes.length} arquetipo(s).`
            : 'Round-robin sobre todos los arquetipos canónicos (default).'}
        </div>
      </div>

      {/* Memoria de runs anteriores */}
      <div className="gen-field-row" style={S.row}>
        <div style={{ ...S.col, flex: 1 }}>
          <label htmlFor="llm-adv-memory-mode" style={{ ...S.label, display: 'block' }}>MODO DE MEMORIA</label>
          <select id="llm-adv-memory-mode"
            style={S.select}
            value={llm.memory_mode ?? 'off'}
            onChange={(e) => {
              const mode = e.target.value
              // Sincronizar use_memory para compatibilidad backward
              setLLMConfig({ memory_mode: mode, use_memory: mode !== 'off' })
            }}
            title="Controla qué contexto histórico recibe el LLM. 'Sin memoria': no inyecta nada. 'Ganadoras': ejemplos de estrategias que pasaron fitness. 'Aprendizajes': lecciones agregadas (arquetipos, triggers, exits frecuentes). 'Ganadoras + aprendizajes': máximo contexto. El resultado de este run siempre se guarda en memoria si pasa fitness."
          >
            <option value="off">Sin memoria</option>
            <option value="winners">Ganadoras</option>
            <option value="lessons">Aprendizajes</option>
            <option value="both">Ganadoras + aprendizajes</option>
          </select>
          <div style={{ color: '#A7B3D0', fontSize: 10, marginTop: 3 }}>
            {(llm.memory_mode ?? 'off') === 'off' && 'El LLM no recibe contexto de runs anteriores.'}
            {(llm.memory_mode ?? 'off') === 'winners' && `Inyecta hasta ${llm.memory_top_n ?? 5} ganadoras (mejores por PF) como referencia.`}
            {(llm.memory_mode ?? 'off') === 'lessons' && 'Inyecta aprendizajes agregados: arquetipos, triggers y exits con edge histórico.'}
            {(llm.memory_mode ?? 'off') === 'both' && `Lecciones agregadas + hasta ${llm.memory_top_n ?? 5} ganadoras. Máximo contexto.`}
            {' '}El resultado de este run siempre se guarda en memoria si pasa fitness.
          </div>
        </div>
        {(llm.memory_mode ?? 'off') !== 'off' && (llm.memory_mode ?? 'off') !== 'lessons' && (
          <div style={{ ...S.col, maxWidth: 150 }}>
            <label htmlFor="llm-adv-memory-top-n" style={{ ...S.label, display: 'block' }}>REFERENCIAS MÁX</label>
            <input id="llm-adv-memory-top-n"
              type="number" step={1} min={1} max={20}
              style={S.input}
              title="Cap superior de cuántas estrategias ganadoras inyectar al prompt (las mejores por PF). Si la memoria tiene menos entradas, se inyectan todas. Más alto NO mejora resultados — los LLMs ignoran ejemplos después del 5°-7° por 'lost in the middle'. Rango útil: 3–7."
              value={llm.memory_top_n ?? 5}
              onChange={(e) => setLLMConfig({ memory_top_n: +e.target.value })}
            />
          </div>
        )}
      </div>

    </section>
    <section className="gen-advanced-group">
    <h3>Indicadores y módulos</h3>
      {/* Módulos */}
      <div style={{ marginBottom: 8 }}>
        <div style={S.label}>MODULOS DE INDICADORES</div>
        <p>Depth no está disponible para LLM: Cribado no tiene feed depth.</p>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}>
          {LLM_MODULE_OPTIONS.map(({ value, label }) => (
            <label key={value} style={S.checkRow}>
              <input
                type="checkbox"
                style={S.checkBox}
                checked={llm.indicator_filters.modules.includes(value)}
                onChange={() => handleModule(value)}
              />
              <span style={{ color: llm.indicator_filters.modules.includes(value) ? '#e5e7eb' : '#A7B3D0' }}>
                {label}
              </span>
            </label>
          ))}
        </div>
      </div>

    </section>
    <section className="gen-advanced-group">
    <h3>Filtros del Cribado</h3>
      <ScreeningGateControls />
    </section>
    <section className="gen-advanced-group gen-advanced-group--wide">
      <h3>Objetivos de fitness</h3>
      {/* Fitness targets */}
      <div style={S.section}>FITNESS TARGETS</div>
      <div data-testid="fitness-targets-note" style={{ fontSize: 10, color: '#A7B3D0', lineHeight: 1.45, margin: '2px 0 8px' }}>
        Tus filtros se aplican <b style={{ color: '#9ca3af' }}>dos veces</b>. 1) <b style={{ color: '#fbbf24' }}>Prefiltro en Cribado</b>:
        descartan candidatas sobre métricas aproximadas. 2) <b style={{ color: '#4ade80' }}>Aprobación en Replay completo</b>:
        se vuelven a aplicar sobre fills fieles; solo eso cuenta como aprobada. MIN TRADES en 0 = mínimo automático en el
        Cribado según la ventana (0,15 por día, piso 5). MIN WR y MIN PAYOUT en 0 = sin ese filtro
        (así vienen por defecto). MIN AVG PNL tiene un interruptor y arranca apagado; al activarlo, 0 exige un promedio no perdedor.
        MAX STAG % en 100 = sin ese filtro (por defecto): mide observaciones de equity sin un nuevo máximo,
        incluidos cierres parciales; no mide tiempo transcurrido.
      </div>
      <div className="gen-field-row" style={S.row}>
        <div style={S.col}>
          <label htmlFor="llm-adv-min-pf" style={{ ...S.label, display: 'block' }}>MIN PF</label>
          <input id="llm-adv-min-pf" type="number" step={0.1} style={S.input}
            title="Profit Factor mínimo aceptable: suma de ganancias / suma de pérdidas. PF &gt; 1 = rentable. PF &gt; 1.5 = bueno. PF &gt; 2 = excelente. Más alto = más estricto. Recomendado para scalping: 1.3–1.6."
            value={llm.fitness_targets.min_pf}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_pf: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-max-dd" style={{ ...S.label, display: 'block' }}>MAX DD %</label>
          <input id="llm-adv-max-dd" type="number" step={1} style={S.input}
            title="Drawdown máximo permitido como porcentaje del capital. Mide la caída máxima desde un pico. Más bajo = más estricto. Recomendado: 10–20%. Un valor muy bajo puede descartar estrategias buenas por un mal período puntual."
            value={llm.fitness_targets.max_dd}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, max_dd: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-min-trades" style={{ ...S.label, display: 'block' }}>MIN TRADES</label>
          <input id="llm-adv-min-trades" type="number" step={5} style={S.input}
            title="Número mínimo de operaciones que la estrategia debe ejecutar en el período de backtest. Evita aprobar estrategias con muy pocas muestras (no estadísticamente significativas). Recomendado: 30–100 según el rango de fechas."
            value={llm.fitness_targets.min_trades}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_trades: +e.target.value } })} />
        </div>
      </div>
      <div className="gen-field-row" style={S.row}>
        <div style={S.col}>
          <label htmlFor="llm-adv-min-wr" style={{ ...S.label, display: 'block' }}>MIN WR %</label>
          <input id="llm-adv-min-wr" type="number" step={1} style={S.input}
            title="Win rate mínimo: porcentaje de trades que cierran en ganancia. Más alto = más estricto. Ojo: un WR alto no implica rentabilidad si el avg loss es mucho mayor que el avg win. Recomendado: 40–55% para scalping con R:R ≥ 1.5."
            value={llm.fitness_targets.min_win_rate}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_win_rate: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-max-consec" style={{ ...S.label, display: 'block' }}>MAX CONSEC</label>
          <input id="llm-adv-max-consec" type="number" style={S.input}
            title="Máximo de pérdidas consecutivas permitidas. Controla el riesgo psicológico y de drawdown en rachas malas. Más bajo = más estricto. Recomendado: 5–8. Valores muy bajos pueden descartar estrategias rentables por rachas normales."
            value={llm.fitness_targets.max_consec_loss}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, max_consec_loss: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-max-stag" style={{ ...S.label, display: 'block' }}>MAX STAG %</label>
          <input id="llm-adv-max-stag" type="number" step={5} min={0} max={100} style={S.input}
            title="Porcentaje máximo de observaciones de equity sin nuevos máximos (incluye cierres parciales). No es tiempo transcurrido. 100 desactiva el filtro."
            value={llm.fitness_targets.max_stagnation ?? 100}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, max_stagnation: +e.target.value } })} />
        </div>
      </div>
      <div className="gen-field-row" style={S.row}>
        <div style={S.col}>
          <label htmlFor="llm-adv-min-avg" style={{ ...S.label, display: 'block' }}>MIN AVG PNL $</label>
          <label><input type="checkbox" aria-label="Activar filtro de PnL promedio"
            checked={llm.fitness_targets.min_avg_pnl_enabled !== false}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_avg_pnl_enabled: e.target.checked } })} /> Activar</label>
          <input id="llm-adv-min-avg" type="number" step={0.1} style={S.input}
            title="PnL promedio mínimo por trade en USD. Usá Activar para habilitar el filtro; 0 exige un promedio no perdedor, no lo desactiva."
            disabled={llm.fitness_targets.min_avg_pnl_enabled === false}
            value={llm.fitness_targets.min_avg_pnl ?? 0}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_avg_pnl: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-min-payout" style={{ ...S.label, display: 'block' }}>MIN PAYOUT</label>
          <input id="llm-adv-min-payout" type="number" step={0.1} min={0} style={S.input}
            title="Ratio avg_win / avg_loss mínimo. Mide cuánto gana un trade ganador en relación a cuánto pierde un trade perdedor. Payout &gt; 1 = gano más de lo que pierdo en promedio. Poner 0 para desactivar. Recomendado: 1.2–1.8 para scalping."
            value={llm.fitness_targets.min_payout ?? 0}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_payout: +e.target.value } })} />
        </div>
        <div style={S.col} />
      </div>

    </section>
    <section className="gen-advanced-group gen-advanced-group--wide">
    <h3>Salidas</h3>
      {/* Exit constraints avanzados */}
      <div style={S.section}>SALIDAS AVANZADAS — LLM</div>
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, alignItems: 'flex-start', marginBottom: 8 }}>
        <div style={{ color: '#A7B3D0', fontSize: 11, lineHeight: 1.5 }}>
          Defaults permisivos para exploración: dan espacio al trade sin volver a TP basura ni cierres prematuros.
          <br />
          <span style={{ color: '#9ca3af' }}>max_hold</span> es el tiempo máximo en posición: si no toca SL/TP antes, se cierra por tiempo.
        </div>
        <button
          type="button"
          onClick={applyRecommendedLLMDefaults}
          title="Restaura defaults recomendados para runs LLM: 5 iteraciones, capital 1000, leverage 1, TP1>=2, max_hold 2h-8h."
          style={{
            background: '#0f172a',
            border: '1px solid #3b82f6',
            borderRadius: 4,
            color: '#93c5fd',
            padding: '4px 10px',
            fontFamily: 'monospace',
            fontSize: 11,
            cursor: 'pointer',
            whiteSpace: 'nowrap',
          }}
        >
          APLICAR DEFAULTS
        </button>
      </div>
      <div className="gen-field-row" style={S.row}>
        <div style={S.col}>
          <label htmlFor="llm-adv-sl-min" style={{ ...S.label, display: 'block' }}>SL MIN %</label>
          <input id="llm-adv-sl-min" type="number" step={0.1} min={0.1} style={S.input}
            title="Stop loss mínimo permitido para el LLM. Más bajo = trades más ajustados; demasiado bajo aumenta stop-outs por ruido."
            value={exitRange('sl_range', [0.3, 1.5], 'sl_range_pct')[0]}
            onChange={(e) => setExitRangeValue('sl_range', 0, e.target.value, [0.3, 1.5], 'sl_range_pct')} />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-sl-max" style={{ ...S.label, display: 'block' }}>SL MAX %</label>
          <input id="llm-adv-sl-max" type="number" step={0.1} min={0.1} style={S.input}
            title="Stop loss máximo permitido para el LLM. Default 1.5% para no matar setups por ruido en fast mode."
            value={exitRange('sl_range', [0.3, 1.5], 'sl_range_pct')[1]}
            onChange={(e) => setExitRangeValue('sl_range', 1, e.target.value, [0.3, 1.5], 'sl_range_pct')} />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-tp1-min" style={{ ...S.label, display: 'block' }}>TP1 RR MIN</label>
          <input id="llm-adv-tp1-min" type="number" step={0.1} min={1} style={S.input}
            title="RR mínimo para TP1. Default 2.0: evita estrategias con edge aparente que no sobreviven fees/slippage."
            value={exitRange('tp1_range', [2.0, 3.5], 'tp_rr_range')[0]}
            onChange={(e) => setExitRangeValue('tp1_range', 0, e.target.value, [2.0, 3.5], 'tp_rr_range')} />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-tp1-max" style={{ ...S.label, display: 'block' }}>TP1 RR MAX</label>
          <input id="llm-adv-tp1-max" type="number" step={0.1} min={1} style={S.input}
            title="RR máximo para TP1. Default 3.5: permite buscar trades con recorrido sin exigir objetivos imposibles."
            value={exitRange('tp1_range', [2.0, 3.5], 'tp_rr_range')[1]}
            onChange={(e) => setExitRangeValue('tp1_range', 1, e.target.value, [2.0, 3.5], 'tp_rr_range')} />
        </div>
      </div>
      <div className="gen-field-row" style={S.row}>
        <div style={S.col}>
          <label htmlFor="llm-adv-tp2-min" style={{ ...S.label, display: 'block' }}>TP2 RR MIN</label>
          <input id="llm-adv-tp2-min" type="number" step={0.1} min={1} style={S.input}
            title="RR mínimo para TP2 si el LLM propone segundo objetivo."
            value={exitRange('tp2_range', [3.0, 5.0])[0]}
            onChange={(e) => setExitRangeValue('tp2_range', 0, e.target.value, [3.0, 5.0])} />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-tp2-max" style={{ ...S.label, display: 'block' }}>TP2 RR MAX</label>
          <input id="llm-adv-tp2-max" type="number" step={0.1} min={1} style={S.input}
            title="RR máximo para TP2."
            value={exitRange('tp2_range', [3.0, 5.0])[1]}
            onChange={(e) => setExitRangeValue('tp2_range', 1, e.target.value, [3.0, 5.0])} />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-hold-min" style={{ ...S.label, display: 'block' }}>MAX HOLD MIN S</label>
          <input id="llm-adv-hold-min" type="number" step={300} min={300} style={S.input}
            title="Tiempo mínimo permitido para max_hold_seconds. 7200s = 2h."
            value={exitRange('max_hold_range', [7200, 28800], 'max_hold_seconds')[0]}
            onChange={(e) => setExitRangeValue('max_hold_range', 0, e.target.value, [7200, 28800], 'max_hold_seconds')} />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-hold-max" style={{ ...S.label, display: 'block' }}>MAX HOLD MAX S</label>
          <input id="llm-adv-hold-max" type="number" step={300} min={300} style={S.input}
            title="Tiempo máximo permitido para max_hold_seconds. 28800s = 8h. Default midpoint ≈ 14400s (4h)."
            value={exitRange('max_hold_range', [7200, 28800], 'max_hold_seconds')[1]}
            onChange={(e) => setExitRangeValue('max_hold_range', 1, e.target.value, [7200, 28800], 'max_hold_seconds')} />
        </div>
      </div>
      <div className="gen-field-row" style={S.row}>
        <div style={S.col}>
          <label htmlFor="llm-adv-tp1-close" style={{ ...S.label, display: 'block' }}>TP1 CLOSE %</label>
          <input id="llm-adv-tp1-close" type="number" step={5} min={1} max={100} style={S.input}
            title="Porcentaje cerrado en TP1. Default 100% para evitar trailing/fees extra durante exploración."
            value={exitRange('tp1_close_range', [100, 100])[0]}
            onChange={(e) => setExitConstraints({ tp1_close_range: [Number(e.target.value), Number(e.target.value)] })} />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-trailing" style={{ ...S.label, display: 'block' }}>TRAILING</label>
          <select id="llm-adv-trailing" style={S.select}
            title="Tipos de trailing permitidos. Breakeven es el default más conservador; none desactiva trailing."
            value={(exitConstraints.trailing_types || ['breakeven'])[0] || 'none'}
            onChange={(e) => setExitConstraints({ trailing_types: e.target.value === 'none' ? [] : [e.target.value] })}>
            <option value="none">none</option>
            <option value="breakeven">breakeven</option>
          </select>
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-ctx" style={{ ...S.label, display: 'block' }}>CTX INVALIDATION</label>
          <select id="llm-adv-ctx" style={S.select}
            title="Para scalping/intraday default deny: el contexto no debe cerrar prematuramente trades del trigger."
            value={exitConstraints.context_invalidation || 'deny'}
            onChange={(e) => setExitConstraints({ context_invalidation: e.target.value })}>
            <option value="deny">deny</option>
            <option value="optional">optional</option>
            <option value="allow">allow</option>
          </select>
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-exhaustion" style={{ ...S.label, display: 'block' }}>EXHAUSTION EXIT</label>
          <select id="llm-adv-exhaustion" style={S.select}
            title="Default deny durante exploración: evita que salidas por agotamiento cierren setups antes de medir edge base."
            value={exitConstraints.exit_on_exhaustion || 'deny'}
            onChange={(e) => setExitConstraints({ exit_on_exhaustion: e.target.value })}>
            <option value="deny">deny</option>
            <option value="optional">optional</option>
            <option value="allow">allow</option>
          </select>
        </div>
      </div>

    </section>
    <section className="gen-advanced-group">
    <h3>Tamaño de posición</h3>
    <p>La configuración de tamaño de posición no está disponible en este formulario LLM.</p>
    </section>
    <section className="gen-advanced-group">
    <h3>Capital y costos</h3>
      {/* Capital + Leverage */}
      <div style={S.section}>BACKTEST CAPITAL</div>
      <div className="gen-field-row" style={S.row}>
        <div style={{ ...S.col, maxWidth: 120 }}>
          <div style={S.label}>CAPITAL USDT</div>
          <input type="number" step={100} style={S.input}
            aria-label="Capital LLM"
            value={llm.initial_capital}
            onChange={(e) => setLLMConfig({ initial_capital: +e.target.value })} />
        </div>
        <div style={{ ...S.col, maxWidth: 80 }}>
          <div style={S.label}>LEVERAGE</div>
          <input type="number" min={1} max={50} style={S.input}
            aria-label="Apalancamiento LLM"
            value={llm.leverage}
            onChange={(e) => setLLMConfig({ leverage: +e.target.value })} />
        </div>
      </div>

    </section>
    <section className="gen-advanced-group">
    <h3>Notificación</h3>
      <SoundNotificationControl
        enabled={!!config.notification_sound_enabled}
        onChange={(v) => setConfig({ notification_sound_enabled: v })}
      />
    </section>
    <section className="gen-advanced-group">
    <h3>Control de run y temperatura</h3>
      <div style={S.section}>CONTROL DE RUN</div>
      <div className="gen-field-row" style={S.row}>
        <div style={S.col}>
          <label htmlFor="llm-adv-max-iter" style={{ ...S.label, display: 'block' }}>MAX ITERACIONES</label>
          <input id="llm-adv-max-iter"
            type="number" step={5} min={1}
            style={S.input}
            title="Número máximo de estrategias que el LLM va a generar y backtestar en este run. Más alto = más tiempo y costo. Rango típico: 20–100. El run para antes si se alcanza TARGET PASADAS o se agota el budget."
            value={llm.max_iterations}
            onChange={(e) => setLLMConfig({ max_iterations: +e.target.value })}
          />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-target" style={{ ...S.label, display: 'block' }}>TARGET PASADAS</label>
          <input id="llm-adv-target"
            type="number" step={1} min={1}
            style={S.input}
            title="Cuántas estrategias deben pasar todos los fitness targets para dar el run por exitoso y detenerlo automáticamente. Más bajo = termina antes. Ejemplo: 3 significa &quot;encontrá 3 estrategias buenas y pará&quot;."
            value={llm.target_passed}
            onChange={(e) => setLLMConfig({ target_passed: +e.target.value })}
          />
        </div>
      </div>
      <div className="gen-field-row" style={S.row}>
        <div style={S.col}>
          <label htmlFor="llm-adv-max-fails" style={{ ...S.label, display: 'block' }}>MAX FALLOS CONSEC</label>
          <input id="llm-adv-max-fails"
            type="number" step={1} min={1}
            style={S.input}
            title="Número máximo de fallos consecutivos (YAML inválido, backtest sin trades, error de parsing) antes de abortar el run. Evita gastar budget si el LLM está generando basura. Recomendado: 3–5."
            value={llm.max_consecutive_failures}
            onChange={(e) => setLLMConfig({ max_consecutive_failures: +e.target.value })}
          />
        </div>
        <div style={S.col}>
          <label htmlFor="llm-adv-patience" style={{ ...S.label, display: 'block' }}>PATIENCE (iter)</label>
          <input id="llm-adv-patience"
            type="number" step={1} min={1}
            style={S.input}
            title="Iteraciones sin mejora del mejor fitness score antes de abortar el run por estancamiento. Más alto = más tolerante al estancamiento. Recomendado: 10–20. Poner 0 o un número alto para desactivar."
            value={llm.no_improvement_patience}
            onChange={(e) => setLLMConfig({ no_improvement_patience: +e.target.value })}
          />
        </div>
      </div>

      {/* Avanzado: Temperature override (max_tokens es tuning interno, no expuesto) */}
      <div className="gen-field-row" style={S.row}>
        <div style={{ ...S.col, flex: 1 }}>
          <label
            style={{ display: 'flex', alignItems: 'center', gap: 8, cursor: 'pointer', padding: '6px 0' }}
            title="Por defecto, el sistema ajusta la temperatura del LLM automáticamente según el progreso del run (exploración inicial → refinamiento → re-exploración si se estanca). Solo activá esto si sabés exactamente qué temperatura querés y por qué."
          >
            <input
              type="checkbox"
              checked={!!llm.temperature_override}
              onChange={(e) => setLLMConfig({ temperature_override: e.target.checked })}
              style={{ cursor: 'pointer' }}
            />
            <span style={{ ...S.label, marginBottom: 0 }}>OVERRIDE TEMPERATURA MANUAL</span>
          </label>
          <div style={{ color: '#A7B3D0', fontSize: 10, marginLeft: 22, marginTop: -2 }}>
            Default: temperatura adaptativa (proporcional al run).
            Exploración inicial 0.7 → refinamiento 0.3 → 0.8 si se estanca → 0.5 después del primer pass.
          </div>
        </div>
        {llm.temperature_override && (
          <div style={{ ...S.col, maxWidth: 130 }}>
            <label htmlFor="llm-adv-temperature" style={{ ...S.label, display: 'block' }}>TEMPERATURA</label>
            <input id="llm-adv-temperature"
              type="number" step={0.1} min={0} max={1}
              style={S.input}
              title="Rango seguro [0.0, 1.0] compatible con todos los modelos. 0.0 = determinista; 0.7 = creativo; 1.0 = máxima diversidad."
              value={llm.temperature}
              onChange={(e) => setLLMConfig({ temperature: +e.target.value })}
            />
          </div>
        )}
      </div>

    </section>
    </div>
  </details>
}
