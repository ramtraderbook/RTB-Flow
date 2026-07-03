/**
 * yamlOverridesParser — minimal, dependency-free YAML key/section extraction
 * used by ConfigPanel's manual overrides ("Cargar desde YAML" / patch YAML
 * before run). Only resolves the specific fields the overrides UI needs —
 * NOT a general YAML parser.
 *
 * Extracted from ConfigPanel.tsx (JD Round 3 B-2 FIX 5) so the
 * `parseOverridesFromYaml` derivation — in particular `trailing_enabled` —
 * is unit-testable in isolation.
 */

// Busca "key: valor" — devuelve el valor como string o null
export function yamlGetValue(content, key) {
  const re = new RegExp(`^\\s*${key}:\\s*(.+)$`, 'm')
  const m = content.match(re)
  if (!m) return null
  const raw = m[1].trim().replace(/^['"]|['"]$/g, '')
  return raw
}

export function yamlGetBool(content, key, defaultVal = null) {
  const v = yamlGetValue(content, key)
  if (v === null) return defaultVal
  if (v === 'true') return true
  if (v === 'false') return false
  return defaultVal
}

export function yamlGetNumber(content, key, defaultVal = null) {
  const v = yamlGetValue(content, key)
  if (v === null) return defaultVal
  const n = parseFloat(v)
  return isNaN(n) ? defaultVal : n
}

export function yamlGetString(content, key, defaultVal = null) {
  const v = yamlGetValue(content, key)
  return v ?? defaultVal
}

// Encuentra el span [startIdx, endIdx) de una sección top-level completa:
// desde el header `section:` hasta (exclusive) la próxima línea top-level
// (no indentada, no comentario) o el fin del string.
// Compartido por yamlGetTopLevelSection (lectura) y yamlReplaceSection
// (escritura) para que ambos lados usen el MISMO algoritmo de límites.
function findTopLevelSectionSpan(content, section) {
  // Bug fix (JD Round 3 B-2 FIX 5, root cause): the previous regex
  //   `^${section}:[\s\S]*?(?=\n\w|$)` with the 'm' flag treated `$` as
  // "end of line", not "end of string" — the lazy `[\s\S]*?` quantifier
  // matched zero extra characters because `$` was already satisfied right
  // after "section:" (end of the header line). This truncated every
  // extraction to just the header ("exit_config:"), so nested fields
  // (stop_loss, trailing, tp1_rr, etc.) never resolved — they all silently
  // fell back to their defaults regardless of the actual YAML content.
  const startRe = new RegExp(`^${section}:.*$`, 'm')
  const startMatch = content.match(startRe)
  if (!startMatch) return null
  const startIdx = startMatch.index
  const afterHeader = startIdx + startMatch[0].length
  const rest = content.slice(afterHeader)
  // Next top-level key: a line starting with a non-whitespace, non-comment char.
  const nextTopRe = /\n[^\s#][^\n]*/
  const nextMatch = rest.match(nextTopRe)
  const endIdx = nextMatch ? afterHeader + nextMatch.index : content.length
  return { startIdx, endIdx }
}

export function yamlGetTopLevelSection(content, section) {
  const span = findTopLevelSectionSpan(content, section)
  if (!span) return ''
  return content.slice(span.startIdx, span.endIdx)
}

export function yamlGetIndentedSection(content, section, indent = 2) {
  const spaces = ' '.repeat(indent)
  const re = new RegExp(`^${spaces}${section}:.*(?:\\n${spaces}  .*)*`, 'm')
  const m = content.match(re)
  return m ? m[0] : ''
}

// Reemplaza o agrega una sección completa al final del YAML
// section: nombre de la sección (ej. "exit_config")
// lines: string de las líneas de esa sección (con indentación correcta)
export function yamlReplaceSection(content, section, lines) {
  // Bug fix: this used to run its own lazy regex
  //   `^${section}:[\s\S]*?(?=\n[\w#]|$)` with the 'm' flag — same root
  // cause as the old yamlGetTopLevelSection bug (`$` means "end of line",
  // not "end of string"). The lazy quantifier stopped matching right after
  // the header line, so `.replace()` only swapped out the header and left
  // the OLD nested body (stop_loss/trailing/etc.) sitting right below the
  // NEW block — a silent duplicate section. PyYAML resolves duplicate keys
  // by taking the LAST occurrence, so the user's override appeared to work
  // in the UI but the actual YAML sent to the backtester silently kept
  // reflecting whichever block happened to be parsed last, not the
  // override that was actually intended. Now shares the exact same span
  // detection as yamlGetTopLevelSection (read side) so both sides agree on
  // where a top-level section starts and ends.
  const span = findTopLevelSectionSpan(content, section)
  if (span) {
    return content.slice(0, span.startIdx) + lines + content.slice(span.endIdx)
  }
  return content.trimEnd() + '\n' + lines + '\n'
}

// Lee los campos de exit_config / position_size del YAML actual para pre-poblar los controles
export function parseOverridesFromYaml(yamlContent) {
  if (!yamlContent.trim()) return null
  const exitConfig = yamlGetTopLevelSection(yamlContent, 'exit_config') || yamlContent
  const stopLoss = yamlGetIndentedSection(exitConfig, 'stop_loss', 2) || exitConfig
  const trailing = yamlGetIndentedSection(exitConfig, 'trailing', 2)
  const positionSize = yamlGetTopLevelSection(yamlContent, 'position_size') || yamlContent
  return {
    sl_pct: yamlGetNumber(stopLoss, 'value', 0.5),
    tp1_rr: yamlGetNumber(exitConfig, 'tp1_rr', 2.0),
    tp1_close_pct: yamlGetNumber(exitConfig, 'tp1_close_pct', 100),
    // Bug fix (JD Round 3 B-2 FIX 5): the old ternary
    //   yamlGetBool(trailing, 'enabled', yamlGetString(exitConfig, 'trailing') === 'null' ? false : false)
    // always defaulted to `false` on both branches, silently disabling
    // trailing when loading a YAML with `trailing: {type: breakeven}` and no
    // explicit `enabled:` key (the documented format). Default now follows
    // whether the trailing block exists at all: present → true, absent →
    // false. An explicit `enabled:` key always wins over this default.
    trailing_enabled: yamlGetBool(trailing, 'enabled', !!trailing),
    trailing_type: yamlGetString(trailing, 'type', 'breakeven'),
    context_invalidation: yamlGetBool(exitConfig, 'context_invalidation', false),
    exit_on_exhaustion: yamlGetBool(exitConfig, 'exit_on_exhaustion', false),
    max_hold_seconds: yamlGetNumber(exitConfig, 'max_hold_seconds', 14400),
    sizing_mode: yamlGetString(positionSize, 'sizing_mode', 'convergence'),
    base_pct: yamlGetNumber(positionSize, 'base_pct', 1.0),
    per_extra_optional: yamlGetNumber(positionSize, 'per_extra_optional', 0.25),
    max_pct: yamlGetNumber(positionSize, 'max_pct', 2.5),
    fixed_usd_amount: yamlGetNumber(positionSize, 'fixed_usd_amount', 100.0),
  }
}
