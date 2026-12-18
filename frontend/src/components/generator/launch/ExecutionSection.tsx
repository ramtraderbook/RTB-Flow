import { DEFAULT_RUN_EXECUTION, type RunExecution } from '../../../hooks/useGenerator'
import HelpPopover from '../HelpPopover'

export function makerExecutionLabel(execution?: RunExecution) {
  if (execution?.entry_order !== 'limit') return null
  return `Maker · ${execution.entry_offset_bps?.toLocaleString('es-AR')} bps · ${execution.entry_timeout_seconds?.toLocaleString('es-AR')} s · TP ${execution.tp_order}`
}

export default function ExecutionSection({ execution = DEFAULT_RUN_EXECUTION, onChange, S }: {
  execution?: RunExecution
  onChange: (value: RunExecution) => void
  S: Record<string, any>
}) {
  const update = (patch: Partial<RunExecution>) => onChange({ ...execution, ...patch })
  return <section className="gen-form-section" aria-label="Tipo de órdenes">
    <h2 className="gen-section-title">Tipo de órdenes <HelpPopover label="Ayuda: Ejecución de órdenes">Se aplica a todas las candidatas de la corrida. Maker usa entrada LIMIT post-only; Cribado solo cuenta señales y Replay Nautilus valida con cruce.</HelpPopover></h2>
    <label>Ejecución de órdenes <select style={S.input} value={execution.entry_order} onChange={event => update({ entry_order: event.target.value === 'limit' ? 'limit' : 'market' })}>
      <option value="market">MARKET (actual)</option>
      <option value="limit">Maker (órdenes limit)</option>
    </select></label>
    {execution.entry_order === 'limit' && <>
      <div><label>Distancia de entrada (bps) <input style={S.input} type="number" min={0} max={1000} step="any"
        value={execution.entry_offset_bps ?? ''} onChange={event => update({ entry_offset_bps: event.target.value === '' ? null : event.target.valueAsNumber })} /></label>
        <HelpPopover label="Ayuda: Distancia de entrada">Distancia pasiva desde el precio de la señal, entre 0 y 1000 puntos básicos.</HelpPopover></div>
      <div><label>Espera máxima (s) <input style={S.input} type="number" min={1} max={18446744073} step={1}
        value={execution.entry_timeout_seconds ?? ''} onChange={event => update({ entry_timeout_seconds: event.target.value === '' ? null : event.target.valueAsNumber })} /></label>
        <HelpPopover label="Ayuda: Espera máxima">Segundos enteros positivos antes de cancelar el resto sin llenar; no pasa a MARKET.</HelpPopover></div>
      <div><label>Orden de take profit <select style={S.input} value={execution.tp_order}
        onChange={event => update({ tp_order: event.target.value === 'limit' ? 'limit' : 'limit_post_only' })}>
        <option value="limit">LIMIT</option><option value="limit_post_only">LIMIT post-only</option>
      </select></label><HelpPopover label="Ayuda: Orden de take profit">Post-only intenta aportar liquidez; si se rechaza por cruce, Replay reintenta como LIMIT normal.</HelpPopover></div>
    </>}
  </section>
}
