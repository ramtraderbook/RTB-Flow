import { useEffect, useState } from 'react'

/**
 * DataAgeBadge — indicador de latencia por panel: muestra la edad del dato más
 * reciente del widget (no la conexión global del header). Tickea cada segundo y
 * colorea según umbrales: fresco (verde), stale (amarillo), muy stale (rojo).
 *
 * Props:
 *   timestamp — epoch ms de la última actualización del dato del panel.
 *   freshMs   — hasta acá se considera fresco (default 5s).
 *   staleMs   — a partir de acá se considera muy stale (default 30s).
 */

const FRESH_MS = 5000
const STALE_MS = 30000

function fmtAge(ms) {
  if (!Number.isFinite(ms) || ms < 0) return '—'
  if (ms < 1000) return '<1s'
  if (ms < 60000) return `${Math.floor(ms / 1000)}s`
  if (ms < 3600000) return `${Math.floor(ms / 60000)}m`
  return `${Math.floor(ms / 3600000)}h`
}

export default function DataAgeBadge({ timestamp, freshMs = FRESH_MS, staleMs = STALE_MS }) {
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])

  const has = Number.isFinite(timestamp) && timestamp > 0
  const age = has ? now - timestamp : Infinity
  const color = !has
    ? 'var(--color-text-muted)'
    : age <= freshMs
      ? 'var(--color-positive)'
      : age <= staleMs
        ? 'var(--color-warning)'
        : 'var(--color-negative)'

  return (
    <span
      className="font-mono inline-flex items-center gap-1"
      title={has ? `Última actualización hace ${fmtAge(age)}` : 'Sin datos'}
      style={{ fontSize: '9px', color, letterSpacing: '0.03em' }}
    >
      <span style={{ width: 5, height: 5, borderRadius: '50%', backgroundColor: color, display: 'inline-block' }} />
      {has ? fmtAge(age) : '—'}
    </span>
  )
}
