import { useEffect, useState } from 'react'
import useStore from '../hooks/useStore'

/**
 * DataAgeBadge — indicador de latencia por panel: muestra la edad del dato más
 * reciente del widget (no la conexión global del header). Tickea cada segundo y
 * colorea según umbrales: fresco (verde), stale (amarillo), muy stale (rojo).
 *
 * Gate de conexión: si el WS global (`store.connected`) está caído, el badge
 * NUNCA muestra "fresco" — aunque el timestamp local sea reciente, un dato que
 * ya no puede actualizarse no es confiable. Ver computeFreshnessColor().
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

/**
 * Función pura de decisión de color/estado — extraída para poder testearla
 * sin renderizar el componente. Reglas:
 *   - Sin timestamp válido → muted (sin datos).
 *   - WS desconectado (`connected === false`) → negative SIEMPRE, sin importar
 *     la edad del timestamp (nunca "fresh" con el WS caído).
 *   - WS conectado → thresholds normales por edad (fresh/warning/negative).
 */
export function computeFreshnessColor({ hasTimestamp, connected, age, freshMs = FRESH_MS, staleMs = STALE_MS }) {
  if (!hasTimestamp) return 'var(--color-text-muted)'
  if (!connected) return 'var(--color-negative)'
  if (age <= freshMs) return 'var(--color-positive)'
  if (age <= staleMs) return 'var(--color-warning)'
  return 'var(--color-negative)'
}

export default function DataAgeBadge({ timestamp, freshMs = FRESH_MS, staleMs = STALE_MS }) {
  const connected = useStore((s) => s.connected)
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])

  const has = Number.isFinite(timestamp) && timestamp > 0
  const age = has ? now - timestamp : Infinity
  const color = computeFreshnessColor({ hasTimestamp: has, connected, age, freshMs, staleMs })

  const title = !connected
    ? 'Desconectado — WS caído'
    : has
      ? `Última actualización hace ${fmtAge(age)}`
      : 'Sin datos'

  return (
    <span
      className="font-mono inline-flex items-center gap-1"
      title={title}
      style={{ fontSize: '9px', color, letterSpacing: '0.03em' }}
    >
      <span style={{ width: 5, height: 5, borderRadius: '50%', backgroundColor: color, display: 'inline-block' }} />
      {has ? fmtAge(age) : '—'}
    </span>
  )
}
