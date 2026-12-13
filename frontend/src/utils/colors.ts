/**
 * Colores por timeframe — REFERENCIA CENTRAL
 * NO cambiar sin actualizar docs/FRONTEND_STYLE_GUIDE.md
 *
 * Progresión visual: corto plazo (verde) → largo plazo (naranja)
 *   5m=🟢esmeralda  15m=🩵cyan  1h=🔵azul  4h=🟣púrpura  1D=🟠naranja
 */

export interface RoleColor {
  bg: string
  text: string
}

// Text color por timeframe
const TF_TEXT_COLORS: Record<string, string> = {
  '5m':  '#34d399',  // esmeralda — Scalping
  '15m': '#22d3ee',  // cyan/teal — Intradía
  '1h':  '#60a5fa',  // azul — Intradía-L
  '4h':  '#a78bfa',  // púrpura — Contexto/IA
  '1D':  '#fb923c',  // naranja — Macro/IA
  '1W':  '#94a3b8',  // gris — sin rol asignado
}

// Badge colors (bg + text) por rol
export const TF_ROLE_COLORS: Record<string, RoleColor> = {
  'Scalping':    { bg: '#0a2a20', text: '#34d399' },
  'Intradía':    { bg: '#0a2a30', text: '#22d3ee' },
  'Intradía-L':  { bg: '#1e3a5f', text: '#60a5fa' },
  'Contexto/IA': { bg: '#2d1f4a', text: '#a78bfa' },
  'Macro/IA':    { bg: '#3a2015', text: '#fb923c' },
}

/**
 * Retorna el color de texto para un timeframe dado.
 * Si el TF no está mapeado, retorna gris neutro.
 * @param tf - Timeframe (5m, 15m, 1h, 4h, 1D, 1W)
 * @returns Hex color
 */
export function tfColor(tf: string): string {
  return TF_TEXT_COLORS[tf] || '#94a3b8'
}
