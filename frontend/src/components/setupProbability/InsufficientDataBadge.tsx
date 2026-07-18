/**
 * StatusPill + InsufficientDataBadge — status chrome for SPE cells.
 *
 * `StatusPill` is the compact `VerdictBadge`-style pill (mirrors
 * `utils/robustnessVerdict.ts`'s VERDICT_COLORS map / `VerdictBadge.tsx`
 * composition): renders the backend-computed `status` VERBATIM, never
 * recomputed client-side — OK green, INSUFFICIENT_DATA neutral gray
 * ("can't tell", never red), DEGRADED amber.
 *
 * `InsufficientDataBadge` is the larger, explicit empty-state block used
 * wherever a cell/detail view has `status: 'INSUFFICIENT_DATA'` — it NEVER
 * renders a fabricated P̂ (spec.md "INSUFFICIENT_DATA cell renders honestly").
 */
import { cellStatusChrome, NEUTRAL, TEXT_MUTED, WARNING, BORDER } from './setupProbabilityTheme'
import { formatNumber } from '../../utils/format'

const styles = {
  pill: (color: string) => ({
    display: 'inline-flex',
    alignItems: 'center' as const,
    gap: 4,
    padding: '2px 8px',
    borderRadius: 4,
    fontSize: 10,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    color: 'white',
    background: color,
    width: 'fit-content',
  }),
  block: {
    border: `1px dashed ${BORDER}`,
    borderRadius: 6,
    padding: '10px 12px',
    color: NEUTRAL,
    fontSize: 11,
  },
  blockTitle: {
    color: NEUTRAL,
    fontWeight: 'bold' as const,
    fontSize: 11,
    marginBottom: 4,
  },
  blockMeta: { color: TEXT_MUTED, fontSize: 10, marginTop: 4 },
  degradedNote: { color: WARNING, fontSize: 10, marginTop: 4 },
}

interface StatusPillProps {
  status?: string | null
}

export function StatusPill({ status }: StatusPillProps) {
  const chrome = cellStatusChrome(status)
  return <span style={styles.pill(chrome.color)}>{chrome.label}</span>
}

interface InsufficientDataBadgeProps {
  /** Sample size actually observed (may be 0..min_n-1) — shown so the
   * operator can tell "n=3" apart from "n=0", never a fabricated P̂. */
  n?: number | null
  minN?: number | null
}

export default function InsufficientDataBadge({ n, minN }: InsufficientDataBadgeProps) {
  return (
    <div style={styles.block} role="status">
      <div style={styles.blockTitle}>Datos insuficientes</div>
      <div>
        No hay suficientes eventos históricos para una estimación confiable de P̂ — nunca se
        fabrica un número.
      </div>
      {(n != null || minN != null) && (
        <div style={styles.blockMeta}>
          n = {n == null ? '—' : formatNumber(n, 0)}
          {minN != null && <> · mínimo requerido = {formatNumber(minN, 0)}</>}
        </div>
      )}
    </div>
  )
}

export function DegradedNote() {
  return (
    <div style={styles.degradedNote}>
      Celda DEGRADADA — se calculó bajo una salvedad de calidad de datos; leer con cautela.
    </div>
  )
}
