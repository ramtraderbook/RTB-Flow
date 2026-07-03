/**
 * textFormat.js — pure text-formatting helpers shared across UI components.
 */

/**
 * Strips the leading signal emoji (🔍 or ⚠️) and any following whitespace from
 * an AI-generated signal string.
 *
 * The previous inline regex (matching "^[emoji-class]" plus trailing spaces) matched the emoji code points but
 * ignored the trailing variation-selector (U+FE0F) attached to ⚠️, which left
 * an orphan surrogate/variation-selector visible in the truncated text. This
 * helper matches the emoji plus an optional variation-selector explicitly.
 *
 * @param {string} signal
 * @returns {string}
 */
export function stripSignalEmoji(signal) {
  if (!signal) return ''
  return signal.replace(/^[\u{1F50D}\u{26A0}]️?\s*/u, '')
}
