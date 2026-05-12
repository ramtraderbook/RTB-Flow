# Manual Tests — StrategyTradesPanel

## Checklist de aceptación

### 1. Instalación

- [ ] `npm list @tanstack/react-virtual` muestra `@tanstack/react-virtual@3.x.x` en `frontend`

---

### 2. Apertura del panel

- [ ] En `ResultsTable`, cada fila de estrategia muestra el botón **Trades** (color violeta/púrpura)
- [ ] En `LLMIterationsTable`, las iteraciones con `outcome=pass` y `strategy_id` muestran el botón **Trades**
- [ ] Al hacer clic en **Trades**, se abre el modal overlay oscuro (fondo semitransparente)
- [ ] El modal muestra el nombre de la estrategia en el header
- [ ] Al hacer clic fuera del panel (en el overlay), el modal se cierra
- [ ] El botón **✕ Cerrar** dentro del panel cierra el modal

---

### 3. Stats Bar (estadísticas globales)

- [ ] Se muestran las cards: **WIN RATE**, **TOTAL PnL**, **AVG PnL**, **MEJOR**, **PEOR**, **TRADES**
- [ ] Las cards muestran valores en formato latino (`$1.234,56`, `+12,34%`)
- [ ] WIN RATE es verde si ≥55%, amarillo si 45–55%, rojo si <45%
- [ ] TOTAL PnL y AVG PnL tienen color verde/rojo según positivo/negativo
- [ ] MEJOR es siempre verde, PEOR es siempre rojo
- [ ] TRADES muestra la duración media en hint (`Dur. media: Xm Ys`)
- [ ] Hay la nota: _"Estadísticas globales de la estrategia — no reflejan el filtro activo"_
- [ ] **Profit Factor NO aparece** (no está en el endpoint de stats; correcto omitirlo)

---

### 4. FilterBar

- [ ] Aparece el toggle All/Wins/Losses/Breakeven y los selectores: dirección, modo de mercado, razón de salida, parciales
- [ ] Por defecto todos están en "todos" (sin filtro)
- [ ] Al cambiar cualquier filtro, la tabla se resetea y recarga desde offset=0
- [ ] El contador de trades a la derecha muestra el total de la respuesta filtrada
- [ ] Las stats NO cambian al cambiar filtros (son globales)

---

### 5. Tabla virtualizada

- [ ] La tabla renderiza correctamente con >500 trades (scroll fluido)
- [ ] Las columnas son: `#`, `DIR`, `ENTRADA`, `ENTRY $`, `SALIDA`, `EXIT $`, `DUR`, `PnL NETO`, `PnL %`, `RAZÓN SALIDA`
- [ ] Las filas tienen efecto zebra (filas pares/impares con fondo diferente)
- [ ] `DIR` muestra badge colorido: verde `LONG`, rojo `SHORT`
- [ ] `PnL NETO` y `PnL %` son verde/rojo según positivo/negativo
- [ ] Timestamps muestran formato latino `DD/MM/YYYY HH:MM:SS`
- [ ] Duración: `1h 23m` / `45m 12s` / `30s`
- [ ] Prices con formato `$95.432,50`

---

### 6. Cabeceras ordenables

- [ ] Las columnas marcadas como sortable muestran el indicador `⇅`
- [ ] Al hacer clic en una columna sortable, muestra `▲` (asc) o `▼` (desc)
- [ ] Al hacer clic en la misma columna, invierte el orden
- [ ] Al cambiar el sort, la tabla se resetea y recarga

---

### 7. Carga progresiva (loadMore)

- [ ] Al montar se cargan los primeros 100 trades
- [ ] Al hacer scroll hasta el final de la tabla, se cargan los siguientes 100 automáticamente (IntersectionObserver)
- [ ] El footer muestra "Cargando más trades..." mientras carga
- [ ] Cuando no hay más trades, el footer muestra `X de Y trades`
- [ ] Si total ≤ pageSize, no aparece el sentinel ni se hacen requests adicionales

---

### 8. Estados edge cases

- [ ] Si la estrategia no tiene trades: mensaje "No hay trades para los filtros seleccionados."
- [ ] Si el backend devuelve 404: muestra "Estrategia no encontrada."
- [ ] Si el backend devuelve 503: muestra "Backend no disponible. Reintentá en un momento."
- [ ] Botón **↺ Recargar** vuelve a cargar trades y stats desde cero
- [ ] No hay flicker al cambiar filtros (trades se vacía visualmente y recarga)

---

### 9. No rompe funcionalidad existente

- [ ] `ResultsTable` sigue mostrando la tabla de estrategias sin cambios
- [ ] El DetailPanel (clic en fila) sigue funcionando correctamente
- [ ] Los botones YAML y Save de `ResultsTable` siguen funcionando
- [ ] `LLMIterationsTable` sigue mostrando iteraciones y el panel de reasoning
- [ ] El botón YAML en `LLMIterationsTable` sigue funcionando

---

### 10. Formato numérico

- [ ] Todos los valores monetarios usan punto de miles y coma decimal (es-AR/es-ES)
- [ ] Ejemplos correctos: `$95.432,50` · `+1.234,56` · `-0,45%`
- [ ] Ejemplos incorrectos (NO deben aparecer): `$95,432.50` · `+1,234.56`

---

### 11. Drawer de detalle de trade

- [ ] Click en una fila de trades abre drawer slide-in desde la derecha
- [ ] Drawer muestra secciones: Resumen, Precios y tiempos, PnL, Excursiones, Posición, Equity curve
- [ ] Tecla `Esc` cierra el drawer
- [ ] Click fuera del drawer cierra el drawer, pero NO cierra el modal de trades
- [ ] Cambiar de trade (click otra fila) actualiza los datos sin parpadeo visible
- [ ] `is_partial=true` muestra badge **Parcial** en Resumen
- [ ] Colores semánticos: PnL+ verde, PnL- rojo, MAE rojo, MFE verde, exit_reason por tipo
- [ ] Todos los números del drawer usan formato latino (`$77.150,06`, `+0,94%`)

---

### 12. Equity curve en drawer

- [ ] Equity curve renderiza dentro del drawer con línea cyan/blue
- [ ] Entry y Exit aparecen como líneas verticales visibles
- [ ] Exit es verde si el trade tiene PnL positivo y rojo si tiene PnL negativo
- [ ] Tooltip muestra `DD/MM HH:MM | $X.XXX,XX`
- [ ] Si la estrategia no tiene equity curve, muestra `Sin equity curve disponible`
