import HelpPopover from './HelpPopover'
import { formatNumber } from '../../utils/format'

type MechanismDiversity = {
  distinct_mechanisms?: unknown; distinct_indicators?: unknown; normalized_entropy?: unknown
  dominant_mechanism?: { direction?: unknown; families?: unknown }; dominant_share?: unknown
  yaml_count?: unknown; unparseable_count?: unknown
}

const isNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const count = (value: unknown) => isNumber(value) ? formatNumber(value, 0) : 'Sin datos'

export default function MechanismDiversityBlock({ diversity, showCounts = false, compact = false }: { diversity?: MechanismDiversity | null; showCounts?: boolean; compact?: boolean }) {
  const data = diversity && typeof diversity === 'object' && !Array.isArray(diversity) ? diversity : {}
  const dominant = data.dominant_mechanism && typeof data.dominant_mechanism === 'object' ? data.dominant_mechanism : {}
  return <section className="gen-quality-card" aria-label="Diversidad de mecanismos">
    <h2 className="gen-diversity-heading">Diversidad de mecanismos</h2>
    <div>Mecanismos distintos: {count(data.distinct_mechanisms)}</div>
    <div>Indicadores distintos: {count(data.distinct_indicators)}</div>
    <details open={compact ? undefined : true}><summary>Más detalles</summary><div>Entropía de mecanismos: {data.normalized_entropy === null ? '—' : isNumber(data.normalized_entropy) ? formatNumber(data.normalized_entropy, 2) : 'Sin datos'}</div>
    <div>Mecanismo dominante: {typeof dominant.direction === 'string' ? `${dominant.direction} · ${Array.isArray(dominant.families) ? dominant.families.join(', ') : ''}` : 'Sin datos'}{isNumber(data.dominant_share) ? ` · ${formatNumber(data.dominant_share * 100, 1)} %` : ''}</div>
    {showCounts && <><div>YAML parseados: {count(data.yaml_count)}</div><div>No parseables: {count(data.unparseable_count)}</div></>}
    <p>No es evidencia financiera.<HelpPopover label="Ayuda: Diversidad de mecanismos">Diversidad de propuestas, no evidencia financiera.</HelpPopover></p></details>
  </section>
}
