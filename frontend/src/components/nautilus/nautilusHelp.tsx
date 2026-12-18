/**
 * nautilusHelp — explicaciones en lenguaje claro para cada control del
 * formulario del backtester Nautilus.
 *
 * Regla para cada entrada: primero QUÉ hace, después CUÁNDO lo cambiarías. Una
 * definición sin una regla de decisión no le sirve a quien tiene el mouse en
 * la mano.
 */

import type { ReactNode } from 'react'
import type { LimitFillRule } from './nautilusApi'
import type { CacheMode, ExecutionMode, PlannerMode } from './nautilusDoctrine'

export interface OptionHelp {
  value: string
  /** Etiqueta corta para el elemento <option>. */
  label: string
  /** Resumen de una línea que se muestra junto al valor elegido. */
  summary: string
  /** Explicación completa que aparece en el tooltip / panel de ayuda. */
  detail: string
  /** Disparador concreto para elegir este valor. */
  pickWhen: string
  disabled?: boolean
  disabledReason?: string
}

// ── Modo de ejecución ─────────────────────────────────────────────────────────

export const EXECUTION_MODE_OPTIONS: Record<ExecutionMode, OptionHelp> = {
  nautilus_trade_fill: {
    value: 'nautilus_trade_fill',
    label: 'Replay Nautilus — fills nativos',
    summary: 'El fiel. Los fills salen del exchange simulado.',
    detail:
      'Cada aggTrade se reproduce tick a tick. Los indicadores se construyen con esos ticks y las órdenes se ejecutan en el SimulatedExchange de Nautilus, igual que lo haría el exchange real. El stop-loss y el take-profit se mandan como órdenes bracket reduce-only y se llenan intrabar, en el orden real de los ticks. Es el único modo cuyo PnL se parece al de paper y real.',
    pickWhen: 'Siempre, salvo que tengas una razón concreta para no hacerlo. Es el modo por defecto y el único camino a un resultado VALIDATED.',
  },
  compat_fixed_slippage: {
    value: 'compat_fixed_slippage',
    label: 'Replay compat — TradeSimulator',
    summary: 'Fills de baseline con slippage fijo. Nunca se certifica.',
    detail:
      'Los indicadores se siguen construyendo con ticks reales, pero los fills los simula el viejo TradeSimulator, que aplica el Slippage % que pusiste arriba en vez de ejecutar contra el book. El motor siempre lo etiqueta COMPAT, por lindos que se vean los números.',
    pickWhen:
      'Cuando reproducís un baseline pre-Nautilus, o cuando comparás contra un run nativo para encontrar dónde difieren los dos motores de fills. También lo exige el cache de Cribado.',
  },
  nautilus_l2_fill: {
    value: 'nautilus_l2_fill',
    label: 'Fills L2 (book-aware) — EXPERIMENTAL',
    summary: 'Solo backtest de sensibilidad; no se puede promover.',
    detail:
      'Reproduce un bundle L2 validado contra el order book reconstruido con cola conservadora. Es EXPERIMENTAL y solo sirve para sensibilidad en backtest: no prueba FIFO del exchange, no habilita paper ni live y nunca promociona una estrategia.',
    pickWhen: 'Cuando tenés manifest, autoridad y proyecto L2 explícitos y querés inspeccionar sensibilidad, nunca para decidir promoción.',
  },
}

export const LIMIT_FILL_RULE_HELP =
  'Solo aplica si el bloque execution activa órdenes maker. Si la estrategia solo gana con toque, no es confiable.'

export const LIMIT_FILL_RULE_OPTIONS: Record<LimitFillRule, OptionHelp> = {
  cross: {
    value: 'cross',
    label: 'Cruce (conservadora)',
    summary: 'El precio tiene que cruzar el límite para que una orden pasiva pueda llenar.',
    detail: 'Un toque no alcanza. El replay no reproduce una cola real de órdenes.',
    pickWhen: 'Usá esta regla como referencia para evaluar la estrategia.',
  },
  touch: {
    value: 'touch',
    label: 'Toque (optimista)',
    summary: 'Un toque en el precio límite puede llenar una orden pasiva.',
    detail: 'Asume fills más favorables que cruce; no certifica que se llenaría en el mercado.',
    pickWhen: 'Compará contra cruce en la misma ventana para medir sensibilidad.',
  },
}

// ── Modo del planner ──────────────────────────────────────────────────────────

export const PLANNER_MODE_INTRO: ReactNode = (
  <>
    Antes de correr un backtest, el <strong>planner de actores</strong> lee tu estrategia y mapea
    cada indicador que usás a un actor de Nautilus. Algunos indicadores todavía no tienen actor: el
    feed de liquidaciones y los detectores de pulling / spoofing / layering del Módulo 3.2. El modo
    del planner decide qué pasa cuando tu estrategia pide uno de esos.
  </>
)

export const PLANNER_MODE_OPTIONS: Record<PlannerMode, OptionHelp> = {
  strict: {
    value: 'strict',
    label: 'strict — no corre si falta un actor',
    summary: 'Aborta si algún indicador no tiene actor.',
    detail:
      'El run no arranca. En vez de un resultado obtenés la lista de los indicadores no soportados. Nada se aproxima en silencio.',
    pickWhen:
      'Cuando validás un finalista antes de paper y querés la prueba de que la estrategia usa solo indicadores que el motor puede calcular de verdad.',
  },
  warn: {
    value: 'warn',
    label: 'warn — corre, pero no certifica',
    summary: 'Corre igual y limita el resultado a EXPERIMENTAL.',
    detail:
      'El run avanza con un plan reducido. Los indicadores no soportados no producen valor y el motor marca el run como WARNING, lo que baja el resultado a EXPERIMENTAL aunque pasen todos los gates de fidelidad. Es honesto: podés mirar, no podés promover.',
    pickWhen: 'Explorando. Querés ver si el resto de la tesis produce algo antes de invertir en portar un indicador.',
  },
  compat: {
    value: 'compat',
    label: 'compat — carga todo, avisa bajito',
    summary: 'Carga todos los actores; los no soportados quedan como notas.',
    detail:
      'Carga el plan canónico completo de actores y baja los indicadores no soportados a advertencias informativas. Lo peligroso: una condición sobre un indicador no soportado se lee como sin-valor, así que la estrategia puede parecer que "corre bien" mientras una de sus patas nunca se evalúa.',
    pickWhen:
      'Rara vez. Depurando el propio planner, o comparando planes. Si lo elegís para que una advertencia desaparezca, te estás mintiendo.',
  },
}

// ── Modo de cache ─────────────────────────────────────────────────────────────

export const CACHE_MODE_OPTIONS: Record<CacheMode, OptionHelp> = {
  none: {
    value: 'none',
    label: 'Sin cache — replay fresco',
    summary: 'Reproduce cada tick. Lento, honesto, promovible.',
    detail:
      'Lee los archivos de aggTrades y reproduce cada trade por los actores de indicadores. Es el único camino que puede dar un resultado VALIDATED, y el único cuyo PnL significa algo.',
    pickWhen: 'Validando un finalista. Cada vez que el número importa.',
  },
  nautilus_native: {
    value: 'nautilus_native',
    label: 'Cribado — snapshots cacheados (solo SCREENING)',
    summary: 'Filtro rápido. Responde "¿genera señales?" y nada más.',
    detail:
      'Evalúa la estrategia contra snapshots de indicadores de 5 minutos precalculados, en vez de reproducir ticks. Los exits se deciden al cierre de vela, así que el PnL y el win rate son aproximados por diseño — es un gap conocido y aceptado, no un bug. Requiere Modo de ejecución = Replay compat y un cache ya construido para el rango de fechas.',
    pickWhen:
      'Cuando estás cribando decenas o cientos de candidatos y solo necesitás saber cuáles generan señales. Nunca rankees por el PnL que reporta.',
  },
}

// ── Campos numéricos y booleanos ──────────────────────────────────────────────

export interface FieldHelp {
  title: string
  detail: string
  pickWhen: string
}

export const FIELD_HELP: Record<string, FieldHelp> = {
  capital: {
    title: 'Capital (USDT)',
    detail:
      'El equity inicial de la cuenta simulada. Los tamaños de posición de tu estrategia son porcentajes de este número, así que cambia tanto el PnL absoluto como, vía sizing, qué trades te alcanza a abrir.',
    pickWhen: 'Ponelo en el tamaño de cuenta que realmente vas a operar. Un backtest sobre 100.000 USDT no te dice nada sobre una cuenta de 500 USDT.',
  },
  leverage: {
    title: 'Apalancamiento',
    detail:
      'Multiplica el poder de compra y, en la misma medida, la velocidad con la que un drawdown se vuelve una liquidación. El motor modela la liquidación y marca el run como liquidado si la cuenta se barre.',
    pickWhen: 'Igualalo al apalancamiento que pondrías en el exchange. Subirlo para que el backtest se vea mejor es como mueren las cuentas.',
  },
  slippagePct: {
    title: 'Slippage %',
    detail:
      'Una penalización fija sobre el precio de fill de cada orden, en porcentaje. Solo existe en el modelo de fills compat — con fills nativos el motor ejecuta contra ticks reales e ignora este campo por completo.',
    pickWhen: 'Solo cuando el Modo de ejecución es Replay compat. Si no, no hace nada, y el formulario te lo va a avisar.',
  },
  feesPct: {
    title: 'Comisión taker %',
    detail:
      'La comisión que se cobra cuando tu orden cruza el spread y toma liquidez. Las entradas a mercado, los stop-loss a mercado y todos los exits bajo el modelo de cierre de vela son takers.',
    pickWhen: 'Ponela en tu tier de comisión real de Binance futures. El default 0,055% es la tasa taker estándar.',
  },
  makerFeesPct: {
    title: 'Comisión maker %',
    detail:
      'La comisión que se cobra cuando tu orden descansa en el book y provee liquidez. Con exits bracket nativos, un take-profit se manda como una orden LIMIT que descansa, así que se llena como maker y se cobra a esta tasa más barata. Nautilus cobra el lado de liquidez real por cada fill.',
    pickWhen:
      'Ponela en tu tier de comisión siempre que corras exits bracket nativos. Dejarla en la tasa taker subestima en silencio el PnL de cada take-profit.',
  },
  maxTicks: {
    title: 'Máximo de ticks',
    detail:
      'Corta el replay después de N ticks de trade por día. Existe para que un desarrollador pueda hacer un smoke-test de que el pipeline corre de punta a punta en segundos en vez de horas.',
    pickWhen:
      'Solo para smoke-tests. Cualquier valor por encima de cero trunca el mercado y limita el resultado a EXPERIMENTAL de forma permanente. Dejalo vacío en cada run cuyos números vayas a leer.',
  },
  latencyMs: {
    title: 'Latencia (ms)',
    detail:
      'Modela el viaje de ida y vuelta entre tu máquina y el exchange. En el default de cero, tus órdenes llegan al exchange en el instante en que dispara la señal — una ventaja que ninguna cuenta real tuvo jamás. Subirla demora cada envío y cada cancelación contra el stream de ticks.',
    pickWhen:
      'Después de que un finalista vuelva VALIDATED. Volvé a correrlo con 30–80 ms. Un edge que se evapora a 50 ms nunca fue un edge; era una medición de tu supuesto de latencia cero.',
  },
  insertLatencyMs: {
    title: 'Latencia extra de envío (ms)',
    detail: 'Se suma a la latencia base, solo para los envíos de órdenes. Modela un exchange que acepta órdenes más lento de lo que cancela.',
    pickWhen: 'Afinando un test de stress de latencia. Dejala en cero salvo que estés modelando una asimetría concreta del exchange.',
  },
  cancelLatencyMs: {
    title: 'Latencia extra de cancelación (ms)',
    detail: 'Se suma a la latencia base, solo para las cancelaciones de órdenes. Una cancelación lenta es como una orden bracket se llena del lado equivocado.',
    pickWhen: 'Afinando un test de stress de latencia. Dejala en cero salvo que estés modelando una asimetría concreta del exchange.',
  },
  imbalanceWarmupDays: {
    title: 'Warmup de imbalance (días)',
    detail:
      'Reproduce esta cantidad de días de aggTrades antes de la fecha de inicio, solo para sembrar el calculador de imbalance y que no arranque en frío el día uno. No extiende la ventana del backtest; no se toma ningún trade durante el warmup.',
    pickWhen:
      'Cuando tu estrategia se apoya en el imbalance y tu ventana arranca de golpe. Si estás cribando contra un cache, este valor tiene que coincidir con el que se usó para construir el cache, o los números no van a cuadrar.',
  },
  legacyBarExits: {
    title: 'Exits legacy por vela',
    detail:
      'Vuelve el stop-loss y el take-profit a la heurística vieja: en vez de llenarse intrabar en el orden real de los ticks, los exits se resuelven al cierre de cada vela de 5 minutos recorriendo mínimo, luego máximo, luego cierre. Era el comportamiento previo a ADR-0009.',
    pickWhen:
      'Solo para reproducir un backtest grabado antes del cambio a bracket nativo, o para aislar si una discrepancia de exit viene del modelo de exit. El trading en vivo todavía usa el modelo legacy, así que también es como aproximás el comportamiento de exit en vivo de hoy.',
  },
  parityReport: {
    title: 'Reporte de paridad',
    detail:
      'Corre los fills nativos junto al modelo compat y agrega un diagnóstico de divergencia a las métricas. Si los dos difieren más allá de la tolerancia, el motor baja el resultado a BLOCKED en vez de dejarte confiar en un número que no puede reconciliar.',
    pickWhen: 'Cuando sospechás que los motores de fills difieren, o como chequeo final paranoico de una estrategia a punto de ir a paper.',
  },
  cacheDir: {
    title: 'Directorio del cache',
    detail: 'Dónde viven los snapshots de Cribado en disco. Se construye con scripts/build_cache_nautilus.py.',
    pickWhen: 'Dejá el default salvo que mantengas varios caches en paralelo.',
  },
}

// ── El ladder, explicado una vez, arriba del formulario ───────────────────────

export const LADDER_INTRO: ReactNode = (
  <>
    <p style={{ margin: '0 0 6px' }}>
      Una estrategia se gana el derecho a operar dinero real subiendo cuatro escalones, y cada
      escalón responde una pregunta distinta.
    </p>
    <ol style={{ margin: 0, paddingLeft: 16, lineHeight: 1.6 }}>
      <li>
        <strong>Cribado</strong> — ¿genera señales? Rápido, y su PnL no significa nada.
      </li>
      <li>
        <strong>Validación</strong> — ¿cuánto habría ganado de verdad? Lento, tick a tick, honesto.
      </li>
      <li>
        <strong>Paper</strong> — ¿sobrevive a un feed en vivo?
      </li>
      <li>
        <strong>Real</strong> — ¿sobrevive a tu propio dinero?
      </li>
    </ol>
    <p style={{ margin: '6px 0 0' }}>
      Esta página cubre los primeros dos. El badge de cada resultado te dice a qué escalón pertenece.
    </p>
  </>
)
