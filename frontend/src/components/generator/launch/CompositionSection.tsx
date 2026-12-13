import HelpPopover from '../HelpPopover'

const EMPTY = { enabled: false, required_modules: [] as string[], required_indicator_patterns: [] as string[], forbidden_indicator_patterns: [] as string[] }

export default function CompositionSection({ llm, setLLMConfig, configErrors = [] }: { llm: any; setLLMConfig: (value: any) => void; configErrors?: string[] }) {
  const composition = llm.composition || EMPTY
  const update = (patch: any) => setLLMConfig({ composition: { ...composition, ...patch } })
  const errors: string[] = []
  if (composition.enabled) {
    for (const field of ['required_modules', 'required_indicator_patterns', 'forbidden_indicator_patterns'] as const) {
      const values: string[] = field === 'required_modules' ? composition[field] : composition[field].map((value: string) => value.trim()).filter(Boolean)
      if (values.some((value) => !value.trim())) errors.push(`La regla ${field} contiene una entrada vacía o inválida`)
      if (new Set(values).size !== values.length) errors.push(`La regla ${field} contiene entradas duplicadas`)
    }
    for (const module of composition.required_modules) {
      if (!llm.indicator_filters.modules.includes(module)) errors.push(`La regla required_modules: ${module} no tiene claves permitidas en el catálogo efectivo`)
    }
    const forbidden = new Set<string>(composition.forbidden_indicator_patterns.map((pattern: string) => pattern.trim()).filter(Boolean))
    for (const pattern of new Set<string>(composition.required_indicator_patterns.map((value: string) => value.trim()).filter(Boolean))) {
      if (forbidden.has(pattern)) errors.push(`El patrón ${pattern} figura como requerido y prohibido`)
    }
  }
  const patterns = (field: 'required_indicator_patterns' | 'forbidden_indicator_patterns', label: string) => <label style={{ display: 'block', marginTop: 8 }}>
    {label}
    <textarea aria-label={label} value={composition[field].join('\n')} onChange={(event) => update({ [field]: event.target.value === '' ? [] : event.target.value.split('\n') })} rows={3} style={{ display: 'block', width: '100%', background: '#0f172a', color: '#e5e7eb' }} />
  </label>
  return <section className="gen-form-section" aria-label="Composición">
    <label><input type="checkbox" checked={composition.enabled} onChange={(event) => update({ enabled: event.target.checked })} /> Composición obligatoria (operador)</label><HelpPopover label="Ayuda: Composición obligatoria"><p>El Generator aplica estas reglas antes del Cribado, independientemente del modelo. Una condición opcional solo cuenta si min_required la fuerza; el brief expresa intención, no reglas. Un patrón por línea (por ejemplo rsi_* o *vwap*); el timeframe se añade a la clave.</p></HelpPopover>
    {composition.enabled && <>
      <fieldset><legend>Módulos requeridos</legend>{llm.indicator_filters.modules.filter((value: string) => ['general', 'orderflow', 'technical'].includes(value)).map((value: string) => <label key={value} style={{ display: 'block' }}><input type="checkbox" checked={composition.required_modules.includes(value)} onChange={(event) => update({ required_modules: event.target.checked ? [...composition.required_modules, value] : composition.required_modules.filter((item: string) => item !== value) })} /> {value}</label>)}</fieldset>
      {patterns('required_indicator_patterns', 'Patrones requeridos')}
      {patterns('forbidden_indicator_patterns', 'Patrones prohibidos')}
    </>}
    {[...errors, ...configErrors].map((error, index) => <p role="alert" key={`${error}-${index}`} style={{ color: '#fca5a5' }}>{error}</p>)}
  </section>
}
