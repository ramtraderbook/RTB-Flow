/**
 * DetailsBlock — renders an arbitrary persisted-evidence JSON object
 * (`StagePanel.details` / `RunReport.in_sample_metrics`) as a flat
 * key:value table, verbatim, null-safe.
 *
 * Runs `redactReservedWindowKeys` first (client-side defense-in-depth, see
 * that module's docstring) — if the backend ever regresses and lets an
 * `oos_from`/`oos_to` key slip into evidence this renders, that key is
 * stripped and a loud warning is shown INSTEAD of the value, never silently.
 *
 * Numeric values are routed through the shared es-AR `formatNumber`
 * (mandatory European format per `CLAUDE.md` "Formato Numérico" — dot
 * thousands, comma decimals) instead of raw `String(v)`. The number of
 * decimals mirrors the original value's own precision (`12.4` → `12,4`,
 * `500` → `500`, `1234.56` → `1.234,56`) rather than forcing a fixed
 * decimal count, since this table renders heterogeneous evidence fields
 * (durations, counts, ratios) with no shared expected precision.
 */
import { redactReservedWindowKeys } from './reservedWindowGuard'
import { formatNumber } from '../../utils/formatNumber'
import { TEXT_MUTED, TEXT_SECONDARY, TEXT_PRIMARY, NEGATIVE, MONO } from './campaignTheme'

/** Converts `n` into a non-exponential decimal string. `Number.prototype
 * .toString()` switches to scientific notation for `|n| < 1e-6` or very
 * large magnitudes (e.g. `(1e-7).toString() === '1e-7'`) — counting digits
 * off THAT string undercounts the decimals and can round a small nonzero
 * value down to a zero-looking display. This never returns exponential
 * notation, so digit-counting on its output is always correct. */
function numberToPlainString(n: number): string {
  const s = n.toString()
  if (!/e/i.test(s)) return s
  const neg = s.startsWith('-')
  const [mantissa, expPart] = (neg ? s.slice(1) : s).split(/e/i)
  const exp = parseInt(expPart, 10)
  const [intPart, fracPart = ''] = mantissa.split('.')
  const digits = intPart + fracPart
  const pointPos = intPart.length + exp
  let result: string
  if (pointPos <= 0) {
    result = '0.' + '0'.repeat(-pointPos) + digits
  } else if (pointPos >= digits.length) {
    result = digits + '0'.repeat(pointPos - digits.length)
  } else {
    result = digits.slice(0, pointPos) + '.' + digits.slice(pointPos)
  }
  return (neg ? '-' : '') + result
}

/** Decimal digit count needed to render `n` without ever rounding a nonzero
 * value down to a zero-looking string, capped to avoid runaway precision
 * from float artifacts (e.g. `0.1 + 0.2`). Operates on `numberToPlainString`
 * (never on the raw, possibly-exponential `toString()`) so small magnitudes
 * like `1e-7`/`2.5e-7` keep their significant digits instead of losing them
 * to scientific notation. */
function decimalPlaces(n: number): number {
  if (n === 0) return 0
  const s = numberToPlainString(Math.abs(n))
  const i = s.indexOf('.')
  if (i === -1) return 0
  const frac = s.slice(i + 1)
  const CAP = 8
  const firstSig = frac.search(/[1-9]/)
  if (firstSig === -1 || firstSig < CAP) return Math.min(frac.length, CAP)
  // The first significant digit falls beyond the normal cap — the value is
  // too small to show under it. Extend just enough to preserve a couple of
  // significant digits instead of silently rounding a nonzero value to "0".
  return Math.min(firstSig + 3, 20)
}

function nestedValue(v: unknown): React.ReactNode {
  if (v !== null && typeof v === 'object') return <ul>{Object.entries(v).map(([key, value]) => <li key={key}>{key}: {nestedValue(value)}</li>)}</ul>
  return <span>{formatValue(v)}</span>
}

function formatValue(v: unknown): string {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'number' && Number.isFinite(v)) {
    // -0 is mathematically zero; render it as "0", not the confusing "-0".
    const value = Object.is(v, -0) ? 0 : v
    return formatNumber(value, decimalPlaces(value))
  }
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

const styles = {
  empty: { color: TEXT_MUTED, fontSize: 10, fontStyle: 'italic' as const },
  warning: {
    color: NEGATIVE,
    fontSize: 10,
    fontWeight: 'bold' as const,
    marginBottom: 4,
  },
  table: {
    width: '100%',
    fontSize: 10,
    fontFamily: MONO,
    borderCollapse: 'collapse' as const,
  },
  keyCell: {
    color: TEXT_SECONDARY,
    padding: '2px 6px 2px 0',
    verticalAlign: 'top' as const,
    whiteSpace: 'nowrap' as const,
  },
  valueCell: { color: TEXT_PRIMARY, padding: '2px 0', wordBreak: 'break-all' as const },
}

export default function DetailsBlock({
  details,
  emptyLabel = 'Sin evidencia adicional',
}: {
  details: Record<string, unknown> | null | undefined
  emptyLabel?: string
}) {
  if (!details) return <div style={styles.empty}>{emptyLabel}</div>

  const { value, redacted } = redactReservedWindowKeys(details)
  const entries = Object.entries(value as Record<string, unknown>)

  return (
    <div>
      {redacted && (
        <div role="alert" style={styles.warning}>
          Se ocultó un campo con una clave reservada de la ventana OOS en esta
          evidencia — nunca debería aparecer aquí; repórtelo como un bug.
        </div>
      )}
      {entries.length === 0 ? (
        <div style={styles.empty}>{emptyLabel}</div>
      ) : (
        <table style={styles.table}>
          <tbody>
            {entries.map(([k, v]) => (
              <tr key={k}>
                <td style={styles.keyCell}>{k}</td>
                <td style={styles.valueCell}>{nestedValue(v)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <details><summary>JSON</summary><pre>{JSON.stringify(value, null, 2)}</pre></details>
    </div>
  )
}
