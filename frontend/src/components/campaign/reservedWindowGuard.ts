/**
 * reservedWindowGuard.ts — client-side defense-in-depth mirror of
 * `backend_nautilus/campaign/reporting.py::_contains_reserved_window_key` /
 * `_reject_reserved_window_leak`.
 *
 * The backend already refuses (`ReportIntegrityError`, HTTP 409) to render
 * any `details`/`in_sample_metrics` payload that contains an `oos_from`/
 * `oos_to` key at ANY nesting level — two Judgment Day rounds closed exactly
 * this leak server-side. This module is the SAME check run again on the
 * client, on whatever arbitrary JSON blob (`StagePanel.details`,
 * `RunReport.in_sample_metrics`, `RunReport.inferred_parameters_json`) this
 * UI is about to render verbatim.
 *
 * Two independent layers, neither trusting the other to stay correct
 * forever (same reasoning as the backend module's own docstring): if this
 * ever fires, it means the backend guard regressed — so this REDACTS (never
 * silently drops without a trace) and reports `redacted: true` so the
 * caller can render a loud, visible warning instead of the value.
 *
 * SCOPE BOUNDARY (honest, not aspirational): this walks object/array keys
 * at any depth, AND additionally parses STRING values that look like a
 * JSON object/array (`inferred_parameters_json` is exactly this — a
 * server-composed JSON blob delivered as a string) and recurses into that
 * parsed structure for the same reserved keys — including a JSON blob
 * nested INSIDE another JSON blob as a string value (double-encoded), since
 * the string-reparse step applies at every depth, not just the top level.
 * For a string that LOOKS like a JSON object/array (starts with `{`/`[`)
 * but fails to parse (e.g. truncated by the backend, one character short
 * of valid JSON), this falls back to a substring check for the reserved
 * key names and redacts FAIL-CLOSED if found — a malformed blob is treated
 * as untrusted rather than rendered verbatim just because it didn't quite
 * parse. It does NOT scan arbitrary prose for date-shaped substrings (e.g.
 * free text like "window 2026-07-01..2026-07-08") or prose that merely
 * happens to contain the words "oos_from"/"oos_to" without ever looking
 * JSON-shaped — that surface is unbounded and out of scope by design. Only
 * the DETECTABLE case (a reserved key, verbatim, inside a mapping, inside a
 * string that parses as JSON at any nesting depth, or inside a JSON-shaped
 * string that fails to parse) is covered.
 */

const RESERVED_WINDOW_KEY_RE = /^oos_(from|to)$/i
// Same key names, but WITHOUT the `^...$` anchors — used only as a
// substring pre-check inside a string that LOOKS like JSON (starts with
// `{`/`[`) but failed to parse (see `stringLeaksReservedKey`). `\b` word
// boundaries keep it from matching a key name embedded inside a longer
// identifier (e.g. `oos_from_note`), mirroring what the anchored key check
// already excludes for real object keys.
const RESERVED_WINDOW_KEY_SUBSTRING_RE = /\boos_(from|to)\b/i

export interface RedactResult<T> {
  value: T
  redacted: boolean
}

/** Best-effort JSON.parse of a string that LOOKS like an object/array
 * literal. Returns `undefined` (never throws) for anything else — plain
 * prose, numbers-as-strings, malformed JSON. */
function tryParseJsonBlob(s: string): unknown {
  const trimmed = s.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return undefined
  try {
    return JSON.parse(trimmed)
  } catch {
    return undefined
  }
}

/** True when the string `value` would leak a reserved key if rendered
 * verbatim: either it parses as JSON and `containsReservedKeyDeep` finds
 * the key inside (recursing through further nested stringified JSON, so
 * double-encoded blobs are covered too — see module docstring), or it
 * LOOKS like a JSON object/array but fails to parse, in which case this
 * falls back to a fail-closed substring check for the reserved key names.
 * Plain prose that doesn't even look JSON-shaped is left alone (documented
 * scope boundary). */
function stringLeaksReservedKey(value: string): boolean {
  const parsed = tryParseJsonBlob(value)
  if (parsed !== undefined) return containsReservedKeyDeep(parsed)
  const trimmed = value.trim()
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return false
  return RESERVED_WINDOW_KEY_SUBSTRING_RE.test(value)
}

/** Recursively checks whether `value` (already-parsed JSON) contains a
 * reserved `oos_from`/`oos_to` key at any depth, without mutating it.
 * String LEAF values are also checked via `stringLeaksReservedKey` — this
 * is what makes a reserved key smuggled inside a nested (possibly
 * double-encoded) stringified-JSON blob detectable, not just a key sitting
 * directly on an object. */
function containsReservedKeyDeep(value: unknown): boolean {
  if (Array.isArray(value)) return value.some((v) => containsReservedKeyDeep(v))
  if (value && typeof value === 'object') {
    return Object.entries(value as Record<string, unknown>).some(
      ([key, v]) => RESERVED_WINDOW_KEY_RE.test(key) || containsReservedKeyDeep(v),
    )
  }
  if (typeof value === 'string') return stringLeaksReservedKey(value)
  return false
}

const REDACTED_STRING_PLACEHOLDER =
  '[REDACTED: campo detectado con una clave reservada de la ventana OOS embebida como JSON]'

function walk(value: unknown, hit: { flag: boolean }): unknown {
  if (Array.isArray(value)) return value.map((v) => walk(v, hit))
  if (value && typeof value === 'object') {
    const out: Record<string, unknown> = {}
    for (const [key, v] of Object.entries(value as Record<string, unknown>)) {
      if (RESERVED_WINDOW_KEY_RE.test(key)) {
        hit.flag = true
        continue
      }
      out[key] = walk(v, hit)
    }
    return out
  }
  if (typeof value === 'string' && stringLeaksReservedKey(value)) {
    hit.flag = true
    return REDACTED_STRING_PLACEHOLDER
  }
  return value
}

/** Recursively strips any `oos_from`/`oos_to` key from `value` (mappings and
 * arrays, any depth — including reserved keys smuggled inside a stringified
 * JSON blob, see module docstring) and reports whether anything was
 * stripped. Never touches non-reserved keys, plain-prose strings, or other
 * primitive values. */
export function redactReservedWindowKeys<T>(value: T): RedactResult<T> {
  const hit = { flag: false }
  const result = walk(value, hit) as T
  return { value: result, redacted: hit.flag }
}
