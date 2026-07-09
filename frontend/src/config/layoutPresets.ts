/**
 * layoutPresets.js — presets de layout por rol + tracks de columna del dashboard.
 *
 * Las 5 columnas del TradingPage:
 *   1 = Órdenes agresivas (tape)      2 = DOM + OB Depth
 *   3 = Footprint + Passive Levels    4 = Señales + Volume + Trade Activity
 *   5 = Indicadores (col configurable)
 *
 * Los presets agrupan columnas por rol operativo. Son un PUNTO DE PARTIDA:
 * el usuario puede togglear columnas individualmente encima de un preset.
 * Ajustar `cols` acá si el trader prefiere otra combinación.
 */

export interface ColumnTrack {
  min: string
  track: string
}

export interface LayoutPreset {
  label: string
  cols: number[]
}

// Sizing de cada track de columna (para construir grid-template-columns dinámico).
// `min` = ancho mínimo de contenido; `track` = tamaño cuando NO es la última visible.
export const COLUMN_TRACKS: Record<number, ColumnTrack> = {
  1: { min: '340px', track: '340px' },
  2: { min: '420px', track: 'minmax(420px, 490px)' },
  3: { min: '400px', track: 'minmax(400px, 500px)' },
  4: { min: '480px', track: 'minmax(480px, 540px)' },
  5: { min: '760px', track: 'minmax(760px, 1fr)' },
}

export const LAYOUT_PRESETS: Record<string, LayoutPreset> = {
  full:     { label: 'Full',     cols: [1, 2, 3, 4, 5] },
  scalping: { label: 'Scalping', cols: [1, 2, 3] },       // tape + DOM + footprint (ejecución)
  depth:    { label: 'Depth',    cols: [2, 3, 5] },       // DOM + footprint + indicadores de profundidad
  research: { label: 'Research', cols: [1, 4, 5] },       // tape + señales + indicadores
}

export const PRESET_ORDER: string[] = ['full', 'scalping', 'depth', 'research']

/**
 * Preset por defecto según ancho de viewport (solo primer load sin preferencia).
 * La suma de mínimos de las 5 columnas es ~2360px; por debajo, arrancar en un
 * preset compacto para que sea usable sin scroll horizontal forzado.
 */
export function presetForWidth(w: number): string {
  if (w >= 2360) return 'full'
  return 'scalping'
}

/**
 * Devuelve el nombre del preset cuyo set de columnas coincide exactamente con
 * colVisible, o null si es una combinación custom.
 */
export function matchPreset(colVisible: Record<number, boolean>): string | null {
  const active = [1, 2, 3, 4, 5].filter((n) => colVisible[n])
  for (const name of PRESET_ORDER) {
    const cols = LAYOUT_PRESETS[name].cols
    if (cols.length === active.length && cols.every((c) => colVisible[c])) return name
  }
  return null
}
