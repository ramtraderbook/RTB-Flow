const presets = [
  ['continuación', 'Explorar continuación de impulso con confirmación de flujo y control de riesgo.'],
  ['reversión', 'Investigar reversión a la media en extremos con confirmación de rechazo.'],
  ['ruptura', 'Investigar rupturas con confirmación y evitar señales en rango.'],
] as const

export default function BriefPresets({ onSelect }: { onSelect: (brief: string) => void }) {
  return <div data-brief-presets className="gen-brief-presets">
    <span>Ejemplos editables; no garantizan resultados.</span>
    <div role="group" aria-label="Ejemplos de brief" style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
      {presets.map(([label, brief]) => <button key={label} type="button" className="gen-brief-preset" aria-label={`Preset: ${label}`} style={{ minHeight: 44, minWidth: 44, paddingTop: 8, paddingBottom: 8, paddingLeft: 12, paddingRight: 12 }} onClick={() => onSelect(brief)}>{label}</button>)}
    </div>
  </div>
}
