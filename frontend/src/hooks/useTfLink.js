/**
 * useTfLink.js — TF linking cross-panel.
 *
 * Todas las tablas por-timeframe comparten `hoveredTf` en uiStore: al pasar el
 * mouse por una fila de un TF, esa MISMA TF se resalta en todas las tablas a la
 * vez, para escanear un horizonte operativo de un vistazo.
 *
 * Uso en una tabla por-TF:
 *   const { hoveredTf, rowProps } = useTfLink()
 *   <div {...rowProps(tf)} style={{ ...base, ...tfHighlight(tf === hoveredTf) }}>
 */

import { useMemo } from 'react'
import useUiStore from '../stores/uiStore'
import { tfColor } from '../utils/colors'

export function useTfLink() {
  const hoveredTf = useUiStore((s) => s.hoveredTf)
  const setHoveredTf = useUiStore((s) => s.setHoveredTf)

  const rowProps = useMemo(
    () => (tf) => ({
      onMouseEnter: () => setHoveredTf(tf),
      onMouseLeave: () => setHoveredTf(null),
    }),
    [setHoveredTf]
  )

  return { hoveredTf, rowProps }
}

/**
 * Estilo de resaltado para una fila linkeada. Devuelve {} si no está activa,
 * para mezclar sin pisar el estilo base de la fila.
 */
export function tfHighlight(active, tf) {
  if (!active) return null
  return {
    boxShadow: `inset 3px 0 0 ${tfColor(tf)}`,
    backgroundColor: 'rgba(96, 165, 250, 0.08)',
  }
}
