/**
 * HelpPanel — shared, collapsible "¿Cómo leo esto?" glossary block for the
 * Setup Probability Engine (SPE) UI (change: spe-ui-explainers). Hidden by
 * default (non-invasive) — clicking the toggle reveals a compact,
 * plain-Spanish glossary covering the opening-context vocabulary, the
 * outcome vocabulary, and the P̂/N/CI/base-vs-dynamic vocabulary, written
 * ONCE here so `ScenarioBoard`, `StudyExplorer` and `BooksBuildTab` never
 * drift out of sync with each other.
 *
 * Purely presentational: static Spanish copy, no data/fetch/business logic
 * — it can never affect any functional behavior of the panel it's mounted
 * in. `testIdPrefix` keeps each tab's toggle/panel independently queryable
 * in tests (`{prefix}-help-toggle` / `{prefix}-help-panel`).
 */
import { useState, type ReactNode } from 'react'
import { BORDER, TEXT_SECONDARY, TEXT_PRIMARY, TEXT_MUTED } from './setupProbabilityTheme'

const styles = {
  toggle: {
    background: 'transparent',
    border: `1px solid ${BORDER}`,
    borderRadius: 4,
    color: TEXT_SECONDARY,
    fontSize: 10,
    padding: '3px 8px',
    cursor: 'pointer',
  },
  panel: {
    marginTop: 6,
    border: `1px dashed ${BORDER}`,
    borderRadius: 6,
    padding: '10px 12px',
    fontSize: 10,
    color: TEXT_SECONDARY,
    lineHeight: 1.7,
  },
  term: { color: TEXT_PRIMARY, fontWeight: 'bold' as const },
  sectionTitle: {
    color: TEXT_MUTED,
    fontSize: 9,
    fontWeight: 'bold' as const,
    textTransform: 'uppercase' as const,
    letterSpacing: '0.04em',
    marginTop: 8,
    marginBottom: 2,
  },
}

interface HelpPanelProps {
  /** Prefix for every `data-testid` this component renders — e.g.
   * `scenario-board`, `study-explorer`, `books-build`. */
  testIdPrefix: string
  /** Optional tab-specific content appended after the shared glossary
   * (e.g. BooksBuildTab's subprocess note). Never required — the shared
   * glossary alone is a complete, honest help panel on its own. */
  extra?: ReactNode
}

export default function HelpPanel({ testIdPrefix, extra }: HelpPanelProps) {
  const [open, setOpen] = useState(false)
  return (
    <div>
      <button
        type="button"
        style={styles.toggle}
        onClick={() => setOpen((v) => !v)}
        data-testid={`${testIdPrefix}-help-toggle`}
        aria-expanded={open}
      >
        ¿Cómo leo esto?
      </button>
      {open && (
        <div style={styles.panel} data-testid={`${testIdPrefix}-help-panel`}>
          <div style={styles.sectionTitle}>Contextos de apertura</div>
          <div>
            <span style={styles.term}>ABOVE_PRIOR_VAH</span>: abrió por encima del VAH previo (arriba del
            área de valor). <span style={styles.term}>BELOW_PRIOR_VAL</span>: por debajo del VAL previo.{' '}
            <span style={styles.term}>INSIDE_PRIOR_VA</span>: dentro del área de valor previa.{' '}
            <span style={styles.term}>INSIDE_PRIOR_RANGE</span>: dentro del rango del día previo, pero
            fuera del área de valor. <span style={styles.term}>ABOVE_ONH</span> /{' '}
            <span style={styles.term}>BELOW_ONL</span>: por encima/debajo del máximo/mínimo de la sesión
            nocturna (overnight). <span style={styles.term}>INSIDE_ON_RANGE</span>: dentro del rango
            overnight. <span style={styles.term}>GAP_UP</span> / <span style={styles.term}>GAP_DOWN</span>:
            abrió con gap alcista/bajista respecto al cierre previo.{' '}
            <span style={styles.term}>NO_GAP</span>: abrió sin gap.
          </div>

          <div style={styles.sectionTitle}>Resultados (outcomes)</div>
          <div>
            Área de Valor: romper un solo extremo / romper ambos extremos / caminar la VA de punta a
            punta. Overnight: romper al menos un extremo, romper ambos, romper solo uno, o fallar un
            extremo y tocar el opuesto. Initial Balance: romper el IB y extenderlo 0,5x / 1x / 1,5x / 2x
            su rango. Gap: tocar el gap o el medio gap. Estacionalidad: tasa de acierto (retorno
            positivo).
          </div>

          <div style={styles.sectionTitle}>P̂ / N / CI</div>
          <div>
            <span style={styles.term}>P̂</span>: de las N veces que se dio este contexto, en qué % ocurrió
            el resultado. <span style={styles.term}>N</span>: tamaño de muestra — cantidad de eventos
            históricos evaluados. <span style={styles.term}>CI</span>: intervalo de confianza Wilson 95% —
            más estrecho significa más confiable.
          </div>

          <div style={styles.sectionTitle}>Base vs. dinámica</div>
          <div>
            <span style={styles.term}>Base</span>: la probabilidad al abrir la sesión, antes de que pase
            nada más. <span style={styles.term}>Dinámica</span>: se actualiza intradía una vez que una
            precondición ya ocurrió hoy (ej.: ya rompió el VAH) — mide un resultado distinto sobre una
            población distinta, nunca se compara directamente contra la tarjeta base.
          </div>

          {extra}
        </div>
      )}
    </div>
  )
}
