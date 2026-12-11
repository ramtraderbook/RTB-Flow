# Paleta propuesta · RTB-Flow

Derivada de la referencia del propietario; propuesta, no reemplazo de producción. Sin reutilizar el logo. OKLCH calculado desde sRGB; contraste WCAG 2 relativo a sRGB, sin redondear para evaluar. Texto normal ≥ 4,5:1; grande ≥ 3:1. Solo pares opacos; overlays y degradados requieren medición adicional.

## Superficies

| Token | Valor | OKLCH | Uso |
|---|---|---|---|
| navy | #0B1026 | 18.2% 0.046 271.6° | superficie navy |
| deep | #121A3A | 23.0% 0.063 270.3° | superficie deep |
| elevated | #1A2448 | 27.2% 0.068 269.8° | superficie elevated |
| raised | #222E54 | 31.1% 0.070 268.9° | superficie raised |

## Texto y marca: contraste frente a superficies

| Token | Valor | OKLCH | Uso | navy | deep | elevated | raised |
|---|---|---|---|---:|---:|---:|---:|
| ivory | #F8F8FB | 98.0% 0.004 286.3° | texto / indicador | 17.75 | 16.05 | 14.25 | 12.48 |
| secondary | #C4CCE4 | 84.7% 0.035 271.0° | texto / indicador | 11.74 | 10.61 | 9.43 | 8.26 |
| muted | #A7B3D0 | 76.7% 0.044 267.6° | texto / indicador | 8.96 | 8.10 | 7.20 | 6.30 |
| indigo | #4F46E5 | 51.1% 0.230 277.0° | marca/fondo | 2.99 | 2.71 | 2.40 | 2.10 |
| electric | #A5B4FC | 78.5% 0.104 274.7° | texto / indicador | 9.44 | 8.53 | 7.58 | 6.64 |
| positive | #22C55E | 72.3% 0.192 149.6° | texto / indicador | 8.26 | 7.47 | 6.63 | 5.81 |
| negative | #EF4444 | 63.7% 0.208 25.3° | texto / indicador | 5.00 | 4.52 | 4.02 | 3.52 |
| negative-light-proposal | #FF9292 | 77.6% 0.132 20.5° | alternativa propuesta | 8.76 | 7.92 | 7.04 | 6.16 |
| warning | #F59E0B | 76.9% 0.165 70.1° | texto / indicador | 8.76 | 7.92 | 7.04 | 6.16 |
| neutral | #94A3B8 | 71.1% 0.035 256.8° | texto / indicador | 7.34 | 6.63 | 5.89 | 5.16 |
| info | #93C5FD | 80.9% 0.096 251.8° | texto / indicador | 10.43 | 9.43 | 8.38 | 7.34 |
| focus | #C4B5FD | 81.1% 0.101 293.6° | texto / indicador | 10.19 | 9.21 | 8.18 | 7.17 |
| tf-5m | #34D399 | 77.3% 0.153 163.2° | horizonte | 9.79 | 8.85 | 7.86 | 6.88 |
| tf-15m | #22D3EE | 79.7% 0.134 211.5° | horizonte | 10.41 | 9.41 | 8.36 | 7.32 |
| tf-1h | #60A5FA | 71.4% 0.143 254.6° | horizonte | 7.40 | 6.69 | 5.94 | 5.21 |
| tf-4h | #A78BFA | 70.9% 0.159 293.5° | horizonte | 6.91 | 6.25 | 5.55 | 4.86 |
| tf-1d | #FB923C | 75.8% 0.159 55.9° | horizonte | 8.31 | 7.52 | 6.68 | 5.85 |

No usar como texto normal ninguna combinación inferior a 4,5:1. Índigo es fondo con marfil (5.93:1). Degradado índigo→violeta decorativo, sin texto hasta medir todos sus puntos. Mantener rojo canónico como indicador; donde no cumpla, usar texto marfil y rojo como símbolo, o considerar la alternativa clara propuesta, sin reemplazar el contrato.

## Contrato existente

Timeframes intactos: 5m #34D399, 15m #22D3EE, 1h #60A5FA, 4h #A78BFA, 1D #FB923C (docs/FRONTEND_STYLE_GUIDE.md:13-17). Verde #22C55E, rojo #EF4444, neutral #94A3B8, advertencia #F59E0B (docs/FRONTEND_STYLE_GUIDE.md:54-57). Ganancia/pérdida: además de color usar signo, flecha y texto; foco visible mediante contorno; cifras tabulares. Referencias: color-expert (OKLCH); financial-ui-patterns (semántica redundante); dashboard-design (jerarquía y contraste); rtb-financial-ui-design (integridad financiera).
