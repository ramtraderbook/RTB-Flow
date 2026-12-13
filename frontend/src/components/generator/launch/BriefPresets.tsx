const presets = [
  ['continuación', 'Explorar continuación de impulso con confirmación de flujo y control de riesgo.'],
  ['reversión', 'Investigar reversión a la media en extremos con confirmación de rechazo.'],
  ['ruptura', 'Investigar rupturas con confirmación y evitar señales en rango.'],
] as const

export default function BriefPresets({ onSelect }: { onSelect: (brief: string) => void }) {
  return <div data-brief-presets>
    <span>Ejemplos editables; no garantizan resultados.</span>
    {presets.map(([label, brief]) => <button className="gen-brief-chip" key={label} type="button" aria-label={`Preset: ${label}`} onClick={() => onSelect(brief)}>{label}</button>)}
  </div>
}
