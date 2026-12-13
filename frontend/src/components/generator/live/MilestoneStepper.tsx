import HelpPopover from '../HelpPopover'

const stages = ['Generando y Cribado', 'Lista corta', 'Validación fuera de muestra']

export default function MilestoneStepper({ state, hasHoldout = false }: { state?: string; hasHoldout?: boolean }) {
  const finished = state === 'VALIDATED' || state === 'COMPLETED_NO_VALIDATED_CANDIDATE' || state === 'FAILED'
  const current = state === 'GENERATING' ? 0 : state === 'SHORTLISTED' ? 1 : state === 'VALIDATING' ? 2 : -1
  const terminal = state === 'VALIDATED' ? 'Validada'
    : state === 'COMPLETED_NO_VALIDATED_CANDIDATE' ? 'Rechazada' : state === 'FAILED' ? 'Fallida' : 'Validada/Rechazada'
  const labels = hasHoldout ? stages : [stages[0], stages[1], 'Validación (sin holdout acreditado)']
  return <><ol className="gen-live-stepper" aria-label="Etapas milestone">
    {[...labels, terminal].map((label, index) => <li key={index}
      className={finished && index === 3 ? (state === 'VALIDATED' ? 'success' : 'loss') : index === current ? 'active' : index < current || (state === 'VALIDATED' && index < 3) ? 'done' : undefined}
      aria-current={index === current ? 'step' : undefined}>{label}</li>)}
  </ol><p style={{ color: 'var(--color-text-secondary)', fontSize: 11 }}>Validada: no implica rentabilidad ni aprobación para operar.<HelpPopover label="Ayuda: Validada">Validada: Replay fresco acotado; no implica rentabilidad ni aprobación para operar.</HelpPopover></p>{state === 'FAILED' && <p style={{ color: 'var(--color-text-secondary)', fontSize: 11 }}>Etapa de interrupción: Sin datos · requiere backend</p>}</>
}
