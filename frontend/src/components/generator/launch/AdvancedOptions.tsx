import DecimalInput from './DecimalInput'
import { supportsLLMCritic } from '../../../hooks/useGenerator'
import { ScreeningGateControls } from '../LaunchReadiness'
import HelpPopover from '../HelpPopover'

export default function AdvancedOptions({ group, count, llm, setLLMConfig, config, setConfig, S, handleModule, ARCHETYPE_OPTIONS, archetypeIsActive, handleArchetype, exitRange, exitConstraints, setExitConstraints, setExitRangeValue, applyRecommendedLLMDefaults, SoundNotificationControl, LLM_MODULE_OPTIONS }: any) {
  return <section className="gen-board-group gen-advanced"><span className="gen-group-count">{count}</span>
    {group === 'experimental' && <><h3>Funciones experimentales</h3>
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
    <h3 className="gen-capitalize">planner y crítico</h3>
{llm.launch_lane === 'classic' && <div>          {llm.features?.hypothesis_planner_v1 && <div style={{ color: '#9ca3af', marginTop: 4 }}>
            <label htmlFor="planner-mode">Modo del planificador</label><HelpPopover label="Ayuda: Modo del planificador"><div>Planificador: {llm.planner_mode === 'embedded' && llm.features?.structured_strategy_draft_v1 ? 'embedded (ficha y estrategia en una sola respuesta)' : 'separate (una llamada adicional, incluida en el presupuesto)'}.</div></HelpPopover>{' '}
              <select id="planner-mode" style={S.select} aria-describedby="planner-mode-hint" value={llm.planner_mode === 'embedded' && llm.features?.structured_strategy_draft_v1 ? 'embedded' : 'separate'}
                onChange={(e) => setLLMConfig({ planner_mode: e.target.value as 'separate' | 'embedded' })}>
                <option value="separate">separate (una llamada adicional)</option>
                <option value="embedded" disabled={!llm.features?.structured_strategy_draft_v1}>embedded (misma llamada; requiere Borrador estructurado)</option>
              </select>
            {!llm.features?.structured_strategy_draft_v1 && <div id="planner-mode-hint">embedded requiere activar «Borrador estructurado».</div>}
            <div>Planificador: {llm.planner_mode === 'embedded' && llm.features?.structured_strategy_draft_v1 ? 'embedded (misma llamada)' : 'separate (llamada adicional en presupuesto)'}.</div>
          </div>}
          {llm.features?.hypothesis_critic_v1 && <label style={S.checkRow}>
            <input type="checkbox" style={S.checkBox} checked={llm.critic_llm === true && supportsLLMCritic(llm.provider)}
              disabled={!supportsLLMCritic(llm.provider)}
              onChange={(e) => setLLMConfig({ critic_llm: e.target.checked })} /> Crítico LLM consultivo (OpenAI o Anthropic directo; una llamada más por iteración, nunca bloquea)
          </label>}
  </div>}
    </>}
    {group === 'memory' && <><h3>Memoria y arquetipos</h3>
      {/* Arquetipos habilitados */}
      <div style={{ marginBottom: 8 }}>
        <div style={S.label}>ARQUETIPOS HABILITADOS <HelpPopover label="Ayuda: Arquetipos habilitados"><div style={{ color: 'var(--secondary)', fontSize: 11, marginTop: 2 }}>
          {Array.isArray(llm.enabled_archetypes) && llm.enabled_archetypes.length > 0
            ? `Round-robin restringido a ${llm.enabled_archetypes.length} arquetipo(s).`
            : 'Round-robin sobre todos los arquetipos canónicos (default).'}
        </div></HelpPopover></div>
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
      </div>

      {/* Memoria de runs anteriores */}
      <div style={S.row}>
        <div style={{ ...S.col, flex: 1 }}>
          <div style={S.label}><span id="llm-memory-mode-label">MODO DE MEMORIA</span> <HelpPopover label="Ayuda: Modo de memoria"><div style={{ color: 'var(--secondary)', fontSize: 11, marginTop: 3 }}>
            {(llm.memory_mode ?? 'off') === 'off' && 'El LLM no recibe contexto de runs anteriores.'}
            {(llm.memory_mode ?? 'off') === 'winners' && `Inyecta hasta ${llm.memory_top_n ?? 5} ganadoras (mejores por PF) como referencia.`}
            {(llm.memory_mode ?? 'off') === 'lessons' && 'Inyecta aprendizajes agregados: arquetipos, triggers y exits con edge histórico.'}
            {(llm.memory_mode ?? 'off') === 'both' && `Lecciones agregadas + hasta ${llm.memory_top_n ?? 5} ganadoras. Máximo contexto.`}
            {' '}El resultado de este run siempre se guarda en memoria si pasa fitness.
          </div></HelpPopover></div>
          <select aria-labelledby="llm-memory-mode-label"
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
        </div>
        {(llm.memory_mode ?? 'off') !== 'off' && (llm.memory_mode ?? 'off') !== 'lessons' && (
          <div style={{ ...S.col, maxWidth: 150 }}>
            <label id="llm-advanced-referencias-m-x-label" style={S.label}>REFERENCIAS MÁX</label>
            <input aria-labelledby="llm-advanced-referencias-m-x-label"
              type="number" step={1} min={1} max={20}
              style={S.input}
              title="Cap superior de cuántas estrategias ganadoras inyectar al prompt (las mejores por PF). Si la memoria tiene menos entradas, se inyectan todas. Más alto NO mejora resultados — los LLMs ignoran ejemplos después del 5°-7° por 'lost in the middle'. Rango útil: 3–7."
              value={llm.memory_top_n ?? 5}
              onChange={(e) => setLLMConfig({ memory_top_n: +e.target.value })}
            />
          </div>
        )}
      </div>

    </>}
    {group === 'modules' && <><h3>Indicadores y módulos</h3>
      {/* Módulos */}
      <div style={{ marginBottom: 8 }}>
        <div style={S.label}>MODULOS DE INDICADORES <HelpPopover label="Ayuda: Módulos de indicadores"><p>Depth no está disponible para LLM: Cribado no tiene feed depth.</p></HelpPopover></div>
        <p>Depth no disponible para LLM en Cribado.</p>
        <label><input type="checkbox" checked={llm.indicator_filters.exclude_families?.includes('oi') ?? false}
          onChange={(event) => {
            const { exclude_families, ...other } = llm.indicator_filters
            const remaining = (exclude_families ?? []).filter((family: string) => family !== 'oi')
            const next = event.target.checked ? [...remaining, 'oi'] : remaining
            setLLMConfig({ indicator_filters: next.length ? { ...other, exclude_families: next } : other })
          }} /> Excluir indicadores de Open Interest (OI)</label>
        <p>Útil para rangos largos: el OI histórico solo está disponible desde el 15/11/2026</p>
        <div style={{ display: 'flex', flexWrap: 'wrap', gap: 10 }}>
          {LLM_MODULE_OPTIONS.map(({ value, label }) => (
            <label key={value} style={S.checkRow}>
              <input
                type="checkbox"
                style={S.checkBox}
                checked={llm.indicator_filters.modules.includes(value)}
                onChange={() => handleModule(value)}
              />
              <span style={{ color: llm.indicator_filters.modules.includes(value) ? '#e5e7eb' : 'var(--secondary)' }}>
                {label}
              </span>
            </label>
          ))}
        </div>
      </div>

    </>}
    {group === 'activity' && <><h3>Filtros del Cribado</h3>
      <ScreeningGateControls /></>}
    {group === 'fitness' && <><h3>Objetivos de fitness <HelpPopover label="Ayuda: Objetivos de fitness"><div style={{ fontSize: 11, color: 'var(--secondary)', lineHeight: 1.45, margin: '2px 0 8px' }}>
        Tus filtros se aplican <b style={{ color: '#9ca3af' }}>dos veces</b>. 1) <b style={{ color: '#fbbf24' }}>Prefiltro en Cribado</b>:
        descartan candidatas sobre métricas aproximadas. 2) <b style={{ color: '#4ade80' }}>Aprobación en Replay completo</b>:
        se vuelven a aplicar sobre fills fieles; solo eso cuenta como aprobada. MIN TRADES en 0 = mínimo automático en el
        Cribado según la ventana (0,15 por día, piso 5). MIN WR y MIN PAYOUT en 0 = sin ese filtro
        (así vienen por defecto). MIN AVG PNL tiene un interruptor y arranca apagado; al activarlo, 0 exige un promedio no perdedor.
        MAX STAG % en 100 = sin ese filtro (por defecto): mide observaciones de equity sin un nuevo máximo,
        incluidos cierres parciales; no mide tiempo transcurrido.
      </div></HelpPopover></h3>
      {/* Fitness targets */}
      <div style={S.section}>FITNESS TARGETS</div>
      <div data-testid="fitness-targets-note">Se aplican dos veces: prefiltro en Cribado (aprox.) y aprobación en Replay completo.</div>
      <div style={S.row}>
        <div style={S.col}>
          <label id="llm-advanced-min-pf-label" style={S.label}>MIN PF</label>
          <DecimalInput aria-labelledby="llm-advanced-min-pf-label"  step={0.1} style={S.input}
            title="Profit Factor mínimo aceptable: suma de ganancias / suma de pérdidas. PF &gt; 1 = rentable. PF &gt; 1.5 = bueno. PF &gt; 2 = excelente. Más alto = más estricto. Recomendado para scalping: 1.3–1.6."
            value={llm.fitness_targets.min_pf}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_pf: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-max-dd-label" style={S.label}>MAX DD %</label>
          <DecimalInput aria-labelledby="llm-advanced-max-dd-label"  step={1} style={S.input}
            title="Drawdown máximo permitido como porcentaje del capital. Mide la caída máxima desde un pico. Más bajo = más estricto. Recomendado: 10–20%. Un valor muy bajo puede descartar estrategias buenas por un mal período puntual."
            value={llm.fitness_targets.max_dd}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, max_dd: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-min-trades-label" style={S.label}>MIN TRADES</label>
          <input aria-labelledby="llm-advanced-min-trades-label" type="number" step={5} style={S.input}
            title="Número mínimo de operaciones que la estrategia debe ejecutar en el período de backtest. Evita aprobar estrategias con muy pocas muestras (no estadísticamente significativas). Recomendado: 30–100 según el rango de fechas."
            value={llm.fitness_targets.min_trades}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_trades: +e.target.value } })} />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <label id="llm-advanced-min-wr-label" style={S.label}>MIN WR %</label>
          <DecimalInput aria-labelledby="llm-advanced-min-wr-label"  step={1} style={S.input}
            title="Win rate mínimo: porcentaje de trades que cierran en ganancia. Más alto = más estricto. Ojo: un WR alto no implica rentabilidad si el avg loss es mucho mayor que el avg win. Recomendado: 40–55% para scalping con R:R ≥ 1.5."
            value={llm.fitness_targets.min_win_rate}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_win_rate: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-max-consec-label" style={S.label}>MAX CONSEC</label>
          <input aria-labelledby="llm-advanced-max-consec-label" type="number" style={S.input}
            title="Máximo de pérdidas consecutivas permitidas. Controla el riesgo psicológico y de drawdown en rachas malas. Más bajo = más estricto. Recomendado: 5–8. Valores muy bajos pueden descartar estrategias rentables por rachas normales."
            value={llm.fitness_targets.max_consec_loss}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, max_consec_loss: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-max-stag-label" style={S.label}>MAX STAG %</label>
          <DecimalInput aria-labelledby="llm-advanced-max-stag-label"  step={5} min={0} max={100} style={S.input}
            title="Porcentaje máximo de observaciones de equity sin nuevos máximos (incluye cierres parciales). No es tiempo transcurrido. 100 desactiva el filtro."
            value={llm.fitness_targets.max_stagnation ?? 100}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, max_stagnation: +e.target.value } })} />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <label id="llm-advanced-min-avg-pnl-label" style={S.label}>MIN AVG PNL $</label>
          <label><input type="checkbox" aria-label="Activar filtro de PnL promedio"
            checked={llm.fitness_targets.min_avg_pnl_enabled !== false}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_avg_pnl_enabled: e.target.checked } })} /> Activar</label>
          <DecimalInput aria-labelledby="llm-advanced-min-avg-pnl-label" step={0.1} style={S.input}
            title="PnL promedio mínimo por trade en USD. Usá Activar para habilitar el filtro; 0 exige un promedio no perdedor, no lo desactiva."
            disabled={llm.fitness_targets.min_avg_pnl_enabled === false}
            value={llm.fitness_targets.min_avg_pnl ?? 0}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_avg_pnl: +e.target.value } })} />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-min-payout-label" style={S.label}>MIN PAYOUT</label>
          <DecimalInput aria-labelledby="llm-advanced-min-payout-label"  step={0.1} min={0} style={S.input}
            title="Ratio avg_win / avg_loss mínimo. Mide cuánto gana un trade ganador en relación a cuánto pierde un trade perdedor. Payout &gt; 1 = gano más de lo que pierdo en promedio. Poner 0 para desactivar. Recomendado: 1.2–1.8 para scalping."
            value={llm.fitness_targets.min_payout ?? 0}
            onChange={(e) => setLLMConfig({ fitness_targets: { ...llm.fitness_targets, min_payout: +e.target.value } })} />
        </div>
        <div style={S.col} />
      </div>

    </>}
    {group === 'exits' && <><h3>Salidas</h3>
      {/* Exit constraints avanzados */}
      <div style={S.section}>SALIDAS AVANZADAS — LLM <HelpPopover label="Ayuda: Salidas avanzadas"><div style={{ color: 'var(--secondary)', fontSize: 11, lineHeight: 1.5 }}>
          Defaults permisivos para exploración: dan espacio al trade sin volver a TP basura ni cierres prematuros.
          <br />
          <span style={{ color: '#9ca3af' }}>max_hold</span> es el tiempo máximo en posición: si no toca SL/TP antes, se cierra por tiempo.
        </div></HelpPopover></div>
      <div style={{ display: 'flex', justifyContent: 'space-between', gap: 8, alignItems: 'flex-start', marginBottom: 8 }}>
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
      <div style={S.row}>
        <div style={S.col}>
          <label id="llm-advanced-sl-min-label" style={S.label}>SL MIN %</label>
          <DecimalInput aria-labelledby="llm-advanced-sl-min-label"  step={0.1} min={0.1} style={S.input}
            title="Stop loss mínimo permitido para el LLM. Más bajo = trades más ajustados; demasiado bajo aumenta stop-outs por ruido."
            value={exitRange('sl_range', [0.3, 1.5], 'sl_range_pct')[0]}
            onChange={(e) => setExitRangeValue('sl_range', 0, e.target.value, [0.3, 1.5], 'sl_range_pct')} />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-sl-max-label" style={S.label}>SL MAX %</label>
          <DecimalInput aria-labelledby="llm-advanced-sl-max-label"  step={0.1} min={0.1} style={S.input}
            title="Stop loss máximo permitido para el LLM. Default 1.5% para no matar setups por ruido en fast mode."
            value={exitRange('sl_range', [0.3, 1.5], 'sl_range_pct')[1]}
            onChange={(e) => setExitRangeValue('sl_range', 1, e.target.value, [0.3, 1.5], 'sl_range_pct')} />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-tp1-rr-min-label" style={S.label}>TP1 RR MIN</label>
          <DecimalInput aria-labelledby="llm-advanced-tp1-rr-min-label"  step={0.1} min={1} style={S.input}
            title="RR mínimo para TP1. Default 2.0: evita estrategias con edge aparente que no sobreviven fees/slippage."
            value={exitRange('tp1_range', [2.0, 3.5], 'tp_rr_range')[0]}
            onChange={(e) => setExitRangeValue('tp1_range', 0, e.target.value, [2.0, 3.5], 'tp_rr_range')} />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-tp1-rr-max-label" style={S.label}>TP1 RR MAX</label>
          <DecimalInput aria-labelledby="llm-advanced-tp1-rr-max-label"  step={0.1} min={1} style={S.input}
            title="RR máximo para TP1. Default 3.5: permite buscar trades con recorrido sin exigir objetivos imposibles."
            value={exitRange('tp1_range', [2.0, 3.5], 'tp_rr_range')[1]}
            onChange={(e) => setExitRangeValue('tp1_range', 1, e.target.value, [2.0, 3.5], 'tp_rr_range')} />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <label id="llm-advanced-tp2-rr-min-label" style={S.label}>TP2 RR MIN</label>
          <DecimalInput aria-labelledby="llm-advanced-tp2-rr-min-label"  step={0.1} min={1} style={S.input}
            title="RR mínimo para TP2 si el LLM propone segundo objetivo."
            value={exitRange('tp2_range', [3.0, 5.0])[0]}
            onChange={(e) => setExitRangeValue('tp2_range', 0, e.target.value, [3.0, 5.0])} />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-tp2-rr-max-label" style={S.label}>TP2 RR MAX</label>
          <DecimalInput aria-labelledby="llm-advanced-tp2-rr-max-label"  step={0.1} min={1} style={S.input}
            title="RR máximo para TP2."
            value={exitRange('tp2_range', [3.0, 5.0])[1]}
            onChange={(e) => setExitRangeValue('tp2_range', 1, e.target.value, [3.0, 5.0])} />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-max-hold-min-s-label" style={S.label}>MAX HOLD MIN S</label>
          <input aria-labelledby="llm-advanced-max-hold-min-s-label" type="number" step={300} min={300} style={S.input}
            title="Tiempo mínimo permitido para max_hold_seconds. 7200s = 2h."
            value={exitRange('max_hold_range', [7200, 28800], 'max_hold_seconds')[0]}
            onChange={(e) => setExitRangeValue('max_hold_range', 0, e.target.value, [7200, 28800], 'max_hold_seconds')} />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-max-hold-max-s-label" style={S.label}>MAX HOLD MAX S</label>
          <input aria-labelledby="llm-advanced-max-hold-max-s-label" type="number" step={300} min={300} style={S.input}
            title="Tiempo máximo permitido para max_hold_seconds. 28800s = 8h. Default midpoint ≈ 14400s (4h)."
            value={exitRange('max_hold_range', [7200, 28800], 'max_hold_seconds')[1]}
            onChange={(e) => setExitRangeValue('max_hold_range', 1, e.target.value, [7200, 28800], 'max_hold_seconds')} />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <label id="llm-advanced-tp1-close-label" style={S.label}>TP1 CLOSE %</label>
          <DecimalInput aria-labelledby="llm-advanced-tp1-close-label"  step={5} min={1} max={100} style={S.input}
            title="Porcentaje cerrado en TP1. Default 100% para evitar trailing/fees extra durante exploración."
            value={exitRange('tp1_close_range', [100, 100])[0]}
            onChange={(e) => setExitConstraints({ tp1_close_range: [Number(e.target.value), Number(e.target.value)] })} />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-trailing-label" style={S.label}>TRAILING</label>
          <select aria-labelledby="llm-advanced-trailing-label" style={S.select}
            title="Tipos de trailing permitidos. Breakeven es el default más conservador; none desactiva trailing."
            value={(exitConstraints.trailing_types || ['breakeven'])[0] || 'none'}
            onChange={(e) => setExitConstraints({ trailing_types: e.target.value === 'none' ? [] : [e.target.value] })}>
            <option value="none">none</option>
            <option value="breakeven">breakeven</option>
          </select>
        </div>
        <div style={S.col}>
          <label id="llm-advanced-ctx-invalidation-label" style={S.label}>CTX INVALIDATION</label>
          <select aria-labelledby="llm-advanced-ctx-invalidation-label" style={S.select}
            title="Para scalping/intraday default deny: el contexto no debe cerrar prematuramente trades del trigger."
            value={exitConstraints.context_invalidation || 'deny'}
            onChange={(e) => setExitConstraints({ context_invalidation: e.target.value })}>
            <option value="deny">deny</option>
            <option value="optional">optional</option>
            <option value="allow">allow</option>
          </select>
        </div>
        <div style={S.col}>
          <label id="llm-advanced-exhaustion-exit-label" style={S.label}>EXHAUSTION EXIT</label>
          <select aria-labelledby="llm-advanced-exhaustion-exit-label" style={S.select}
            title="Default deny durante exploración: evita que salidas por agotamiento cierren setups antes de medir edge base."
            value={exitConstraints.exit_on_exhaustion || 'deny'}
            onChange={(e) => setExitConstraints({ exit_on_exhaustion: e.target.value })}>
            <option value="deny">deny</option>
            <option value="optional">optional</option>
            <option value="allow">allow</option>
          </select>
        </div>
      </div>

    </>}
    {group === 'capital' && <><h3>Tamaño de posición <HelpPopover label="Ayuda: Tamaño de posición"><p>La configuración de tamaño de posición no está disponible en este formulario LLM.</p></HelpPopover></h3>
    <p>Tamaño de posición no disponible en LLM.</p>
    <h3>Capital y costos</h3>
      {/* Capital + Leverage */}
      <div style={S.section}>BACKTEST CAPITAL</div>
      <div style={S.row}>
        <div style={{ ...S.col, maxWidth: 120 }}>
          <label id="llm-advanced-capital-usdt-label" style={S.label}>CAPITAL USDT</label>
          <DecimalInput aria-labelledby="llm-advanced-capital-usdt-label"  step={100} style={S.input}
            aria-label="Capital LLM"
            value={llm.initial_capital}
            onChange={(e) => setLLMConfig({ initial_capital: +e.target.value })} />
        </div>
        <div style={{ ...S.col, maxWidth: 80 }}>
          <label id="llm-advanced-leverage-label" style={S.label}>LEVERAGE</label>
          <input aria-labelledby="llm-advanced-leverage-label" type="number" min={1} max={50} style={S.input}
            aria-label="Apalancamiento LLM"
            value={llm.leverage}
            onChange={(e) => setLLMConfig({ leverage: +e.target.value })} />
        </div>
      </div>

    </>}
    {group === 'loop' && <><h3>Notificación</h3>
      <SoundNotificationControl
        enabled={!!config.notification_sound_enabled}
        onChange={(v) => setConfig({ notification_sound_enabled: v })}
      />
    <h3>Control de run y temperatura</h3>
      <div style={S.section}>CONTROL DE RUN</div>
      <div style={S.row}>
        <div style={S.col}>
          <label id="llm-advanced-max-iteraciones-label" style={S.label}>MAX ITERACIONES</label>
          <input aria-labelledby="llm-advanced-max-iteraciones-label"
            type="number" step={5} min={1}
            style={S.input}
            title="Número máximo de estrategias que el LLM va a generar y backtestar en este run. Más alto = más tiempo y costo. Rango típico: 20–100. El run para antes si se alcanza TARGET PASADAS o se agota el budget."
            value={llm.max_iterations}
            onChange={(e) => setLLMConfig({ max_iterations: +e.target.value })}
          />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-target-pasadas-label" style={S.label}>TARGET PASADAS</label>
          <input aria-labelledby="llm-advanced-target-pasadas-label"
            type="number" step={1} min={1}
            style={S.input}
            title="Cuántas estrategias deben pasar todos los fitness targets para dar el run por exitoso y detenerlo automáticamente. Más bajo = termina antes. Ejemplo: 3 significa &quot;encontrá 3 estrategias buenas y pará&quot;."
            value={llm.target_passed}
            onChange={(e) => setLLMConfig({ target_passed: +e.target.value })}
          />
        </div>
      </div>
      <div style={S.row}>
        <div style={S.col}>
          <label id="llm-advanced-max-fallos-consec-label" style={S.label}>MAX FALLOS CONSEC</label>
          <input aria-labelledby="llm-advanced-max-fallos-consec-label"
            type="number" step={1} min={1}
            style={S.input}
            title="Número máximo de fallos consecutivos (YAML inválido, backtest sin trades, error de parsing) antes de abortar el run. Evita gastar budget si el LLM está generando basura. Recomendado: 3–5."
            value={llm.max_consecutive_failures}
            onChange={(e) => setLLMConfig({ max_consecutive_failures: +e.target.value })}
          />
        </div>
        <div style={S.col}>
          <label id="llm-advanced-patience-iter-label" style={S.label}>PATIENCE (iter)</label>
          <input aria-labelledby="llm-advanced-patience-iter-label"
            type="number" step={1} min={1}
            style={S.input}
            title="Iteraciones sin mejora del mejor fitness score antes de abortar el run por estancamiento. Más alto = más tolerante al estancamiento. Recomendado: 10–20. Poner 0 o un número alto para desactivar."
            value={llm.no_improvement_patience}
            onChange={(e) => setLLMConfig({ no_improvement_patience: +e.target.value })}
          />
        </div>
      </div>

      {/* Avanzado: Temperature override (max_tokens es tuning interno, no expuesto) */}
      <div style={S.row}>
        <div style={{ ...S.col, flex: 1, display: 'flex', alignItems: 'center' }}>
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
          </label><HelpPopover label="Ayuda: Temperatura adaptativa"><div style={{ color: 'var(--secondary)', fontSize: 11 }}>
            Default: temperatura adaptativa (proporcional al run).
            Exploración inicial 0.7 → refinamiento 0.3 → 0.8 si se estanca → 0.5 después del primer pass.
          </div></HelpPopover>
        </div>
        {llm.temperature_override && (
          <div style={{ ...S.col, maxWidth: 130 }}>
            <label id="llm-advanced-temperatura-label" style={S.label}>TEMPERATURA</label>
            <DecimalInput aria-labelledby="llm-advanced-temperatura-label"
               step={0.1} min={0} max={1}
              style={S.input}
              title="Rango seguro [0.0, 1.0] compatible con todos los modelos. 0.0 = determinista; 0.7 = creativo; 1.0 = máxima diversidad."
              value={llm.temperature}
              onChange={(e) => setLLMConfig({ temperature: +e.target.value })}
            />
          </div>
        )}
      </div>

  </>}
  </section>
}
