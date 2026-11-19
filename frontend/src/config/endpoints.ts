// Centraliza los endpoints backend del frontend (día del juicio, tech-debt de
// conexiones): un solo lugar para derivar host/protocolo, con override por env.
//
// Prioridad de resolución (para ambas constantes):
//   1. Variable de entorno explícita (VITE_API_BASE_URL / VITE_WS_URL) — deploy
//      en otro host/puerto (túnel, LAN fija, HTTPS con proxy, etc).
//   2. Host actual (window.location.hostname) — soporta acceso por IP de LAN
//      sin config extra, y sigue funcionando en dev local (localhost).
//   3. 'localhost' — fallback para entornos sin `window` (SSR/tests).

// Base HTTP del backend. Prioridad: env explícito > host actual (soporta LAN por IP) > localhost.
export const API_BASE: string =
  import.meta.env.VITE_API_BASE_URL ||
  (typeof window !== 'undefined'
    ? `${window.location.protocol}//${window.location.hostname}:8000`
    : 'http://localhost:8000')

// Base WS. Usa wss:// automáticamente si la página es https (evita mixed-content).
export const WS_BASE: string =
  import.meta.env.VITE_WS_URL ||
  (typeof window !== 'undefined'
    ? `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.hostname}:8000`
    : 'ws://localhost:8000')

// El perfil Lab usa el proxy del origen de la página; otros perfiles conservan Data.
const isLab = import.meta.env.VITE_APP_PROFILE === 'lab'
const labOrigin = typeof window !== 'undefined' ? window.location.origin : ''
export const LAB_API_BASE: string = import.meta.env.VITE_LAB_URL || (isLab && labOrigin ? labOrigin : API_BASE)
export const LAB_WS_BASE: string = import.meta.env.VITE_LAB_WS_URL || (isLab && labOrigin ? labOrigin.replace(/^http/, 'ws') : WS_BASE)
