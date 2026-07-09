/**
 * clampRangePair — keeps a [min, max] tuple always ordered (min <= max) when
 * the user edits one side independently.
 *
 * Mirrors the pattern already used by ConfigPanel's `num_indicators` control:
 * - Editing the MIN field (index 0): new min = value; if value pushes past
 *   the current max, the max is dragged up to match (never min > max).
 * - Editing the MAX field (index 1): new max = value; if value drops below
 *   the current min, the min is dragged down to match.
 *
 * @param pair - current [min, max]
 * @param index - which side is being edited
 * @param value - new value for that side
 * @returns corrected [min, max]
 */
export function clampRangePair(
  pair: readonly number[],
  index: 0 | 1,
  value: number,
): [number, number] {
  const [min, max] = pair
  if (index === 0) {
    return [value, Math.max(value, max)]
  }
  return [Math.min(min, value), value]
}
