// UTC, independent of the browser's local timezone.
export function formatUtcTimestamp(value: unknown): string {
  if (typeof value !== 'number' || !Number.isFinite(value)) return 'No disponible'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return 'No disponible'
  const pad = (part: number) => String(part).padStart(2, '0')
  return `${pad(date.getUTCDate())}/${pad(date.getUTCMonth() + 1)}/${date.getUTCFullYear()} ${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(date.getUTCSeconds())} UTC`
}
