# Informe por evaluación

Abrí **Informe completo** desde Ejecuciones, Resultados o una evaluación de
Biblioteca. La URL identifica campaña y candidato:
`/campaigns/:campaignId/candidates/:candidateId/report`.
La asociación a una configuración no hereda aprobación de otras evaluaciones.

## Qué muestra

- Resumen: estado registrado, identidad YAML disponible y reporte IS existente.
- Backtesting IS: Smoke, Cribado y Replay, sin confundir actividad con PnL validado.
- Walk-forward: evidencia persistida; no hay contrato público de series de folds.
- Sensibilidad y Monte Carlo: detalles del gate; diagnósticos no son aprobación.
- Escenarios de robustez y OOS: evidencia disponible y ausencias explícitas.
- Etapas adicionales e historial: sin descartar gates no incluidos en las secciones anteriores.

Cada sección reutiliza los paneles existentes. La integridad re-verificada se
distingue de evidencia sin re-verificar. Un rechazo temprano no significa que
se ejecutaron las etapas restantes. Los reportes de estado, run y transiciones
se consultan por separado: un error no oculta las otras lecturas.
Si la identidad devuelta no coincide con la URL, ese reporte se rehúsa.

## Límites importantes

El reporte IS existente contiene métricas de **Smoke**, no un resumen financiero
de Replay. Los detalles de Replay están en su propio gate. Las APIs actuales no
exponen series tipadas de operaciones/equity, folds ni muestras/distribuciones
Monte Carlo: no se fabrican curvas para suplirlas. El OOS reservado sigue oculto.

Los paneles muestran el estado y la evidencia de etapa actuales del candidato;
un enlace desde un intento histórico no reconstruye un informe histórico de
ese intento. La lista lo advierte expresamente. Esto no arma paper, testnet ni real.

## Navegación y lecturas

Los enlaces a secciones y el regreso a `/campaigns?view=results` funcionan por
teclado. La URL del informe puede abrirse directamente o en otra pestaña.
**Actualizar informe** repite sólo las tres lecturas del candidato. No hay
polling ni comandos de ejecución. **Vista rápida** conserva el detalle inline.

IDs containing `/` or `\\`, and the IDs `.` and `..`, cannot be created, so every evaluation the CLI admits has an addressable report URL.
