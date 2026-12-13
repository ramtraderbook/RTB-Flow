# Sistema visual · Generator

Fuente: tokens existentes de Tailwind v4; no hay tailwind config en frontend. Los prototipos usan los fallbacks genéricos del sistema, no cargan Inter ni JetBrains Mono.

## Color

| Token | Valor | Uso | Fuente |
|---|---|---|---|
| `--color-bg` | `#0a0e17` | Estructura | `frontend/src/styles/globals.css` |
| `--color-panel` | `#111827` | Estructura | `frontend/src/styles/globals.css` |
| `--color-panel-alt` | `#0d1117` | Estructura | `frontend/src/styles/globals.css` |
| `--color-row-alt` | `#1a2332` | Estructura | `frontend/src/styles/globals.css` |
| `--color-border` | `#1e293b` | Estructura | `frontend/src/styles/globals.css` |
| `--color-text` | `#e2e8f0` | Texto | `frontend/src/styles/globals.css` |
| `--color-text-secondary` | `#94a3b8` | Texto | `frontend/src/styles/globals.css` |
| `--color-focus-ring` | `#3b82f6` | Foco | `frontend/src/styles/globals.css` |
| `--color-warning` | `#f59e0b` | Advertencia | `frontend/src/styles/globals.css` |
| `--color-tf-5m` | `#34d399` | Identificación de timeframe | `frontend/src/styles/globals.css` |
| `--color-tf-15m` | `#22d3ee` | Identificación de timeframe | `frontend/src/styles/globals.css` |
| `--color-tf-1h` | `#60a5fa` | Identificación de timeframe | `frontend/src/styles/globals.css` |
| `--color-tf-4h` | `#a78bfa` | Identificación de timeframe | `frontend/src/styles/globals.css` |
| `--color-tf-1d` | `#fb923c` | Identificación de timeframe | `frontend/src/styles/globals.css` |

## Tipografía

| Token | Valor | Uso | Fuente |
|---|---|---|---|
| `--font-sans` | `'Inter', sans-serif` | Texto; prototipos: fallback `sans-serif` | `frontend/src/styles/globals.css` |
| `--font-mono` | `'JetBrains Mono', monospace` | Datos; prototipos: fallback `monospace` | `frontend/src/styles/globals.css` |

## Base

| Token | Valor | Uso | Fuente |
|---|---|---|---|
| `body font-size` | `15px` | Texto base | `frontend/src/styles/globals.css` |
| `body line-height` | `1.5` | Interlineado base | `frontend/src/styles/globals.css` |

Los colores de timeframe se aplican exclusivamente a horizontes; texto de estado mantiene contraste con texto primario. Componentes son propuestas, no tokens existentes.
