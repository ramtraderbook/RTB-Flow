/**
 * ResultsPanel — the full read-out of a completed backtest.
 *
 * The design goal is that the trust level of the numbers is impossible to miss:
 * the class explainer card sits above the metrics, a SCREENING run visibly
 * suppresses its PnL tiles and offers a one-click promotion, and every gate or
 * plan caveat is stated in plain language rather than a terse coloured banner.
 */

import type { ReactNode } from 'react'
import MetricsGrid from './MetricsGrid'
import EquityCurveChart from './EquityCurveChart'
import ExecutionQualityPanel from './ExecutionQualityPanel'
import MakerExecutionPanel from './MakerExecutionPanel'
import TradesDetailTable from './TradesDetailTable'
import { RESULT_CLASS_META, type ResultClass, type Severity } from './nautilusDoctrine'
import type { L2ExperimentalAudit, RunResult } from './nautilusApi'
import {
  tradesToCsv,
  tradesCsvFilename,
  metricsToJson,
  downloadBlob,
  type TradeRow,
} from '../../utils/exportNautilus'
import { formatNumber, formatPnl } from '../../utils/formatNumber'

interface ResultsPanelProps {
  result: RunResult
  /** Applies the Validación preset so the user can re-run a SCREENING hit honestly. */
  onPromote: () => void
}

const MONO = 'var(--font-mono)'

const SEV_COLOR: Record<Severity, string> = {
  ok: 'var(--color-positive)',
  info: 'var(--color-info)',
  warn: 'var(--color-warning)',
  danger: 'var(--color-negative)',
}

const CLASS_TONE: Record<ResultClass, string> = {
  VALIDATED: 'var(--color-positive)',
  SCREENING: 'var(--color-warning)',
  COMPAT: 'var(--color-warning)',
  EXPERIMENTAL: 'var(--color-negative)',
  BLOCKED: 'var(--color-negative)',
}

function Badge({ tone, title, children }: { tone: string; title?: string; children: ReactNode }) {
  return (
    <span
      title={title}
      style={{
        display: 'inline-block',
        padding: '2px 7px',
        borderRadius: 4,
        border: `1px solid ${tone}`,
        color: tone,
        fontSize: 10,
        fontWeight: 'bold',
        letterSpacing: '0.05em',
      }}
    >
      {children}
    </span>
  )
}

function SectionHeader({ children }: { children: ReactNode }) {
  return (
    <div
      style={{
        marginTop: 14,
        marginBottom: 6,
        paddingBottom: 3,
        borderBottom: '1px solid var(--color-border)',
        color: 'var(--color-text-secondary)',
        fontSize: 11,
        letterSpacing: '0.06em',
      }}
    >
      {children}
    </div>
  )
}

function Callout({ tone, children }: { tone: 'warn' | 'danger' | 'info'; children: ReactNode }) {
  const color =
    tone === 'danger'
      ? 'var(--color-negative)'
      : tone === 'warn'
        ? 'var(--color-warning)'
        : 'var(--color-info)'
  return (
    <div
      style={{
        marginTop: 8,
        padding: '6px 9px',
        borderRadius: 4,
        border: `1px solid ${color}`,
        color,
        fontSize: 10,
        lineHeight: 1.5,
        whiteSpace: 'pre-wrap',
      }}
    >
      {children}
    </div>
  )
}

const execTone = (mode: string | undefined): string =>
  mode === 'nautilus_trade_fill'
    ? 'var(--color-positive)'
    : mode === 'compat_fixed_slippage'
      ? 'var(--color-info)'
      : 'var(--color-negative)'

const unavailable = (value: unknown): string => {
  if (value === null || value === undefined || value === '') return 'No disponible / no medido'
  return typeof value === 'string' ? value : JSON.stringify(value)
}

function L2AuditPanel({ audit }: { audit?: L2ExperimentalAudit }) {
  const rows: Array<[string, unknown]> = [
    ['Clase de evidencia', audit?.evidence_class],
    ['Límite de evidencia', audit?.fixture_vs_production],
    ['Mecánica de ejecución', audit?.execution_mechanics],
    ['Identidad manifest/binding', audit?.manifest_identity],
    ['Hashes L2 crudo', audit?.raw_l2_hashes],
    ['Hashes auxiliares', audit?.auxiliary_hashes],
    ['Identidad de estrategia', audit?.loaded_strategy_identity],
    ['Identidad de configuración', audit?.loaded_config_identity],
    ['Identidad de ejecución', audit?.execution_identity],
    ['Segmentos elegibles limpios', audit?.clean_eligible_segments],
    ['Segmentos excluidos', audit?.excluded_segments],
    ['Gaps / CLEAR / reseed', audit?.gap_clear_reseed],
    ['Fills nativos genuinos', audit?.genuine_native_fills],
    ['Trades completamente contenidos', audit?.fully_contained_trades],
    ['Órdenes / posiciones censuradas', audit?.censorship],
    ['Evidencia de gate', audit?.gate_evidence],
    ['Auditoría macro de orden fija', audit?.fixed_order_macro_decision_audit],
    ['Streaming acotado', audit?.streaming],
    ['Advertencia de cola', audit?.queue_warning],
    ['Declaración FIFO de exchange', audit?.exchange_fifo_claim],
    ['Archivo bucket', audit?.bucket_archive_disclaimer],
  ]
  return (
    <>
      <Callout tone="danger">
        L2 EXPERIMENTAL — Sólo backtest de sensibilidad; no promocionable, paper, testnet ni live. El modelado de cola es conservador: no es evidencia de mercado capturado ni FIFO de exchange.
      </Callout>
      <SectionHeader>AUDITORÍA L2 EXPERIMENTAL</SectionHeader>
      <div style={{ display: 'grid', gap: 4, fontSize: 10, color: 'var(--color-text-secondary)' }}>
        {rows.map(([label, value]) => <div key={label}><strong>{label}: </strong>{unavailable(value)}</div>)}
      </div>
    </>
  )
}

interface BreakdownRow {
  count?: number
  trades?: number
  win_rate?: number
  total_pnl?: number
  avg_pnl?: number
}

function pnlTone(v: number | undefined): string {
  if (v == null) return 'var(--color-neutral)'
  return v > 0 ? 'var(--color-positive)' : v < 0 ? 'var(--color-negative)' : 'var(--color-warning)'
}

const th: React.CSSProperties = {
  padding: '3px 6px',
  borderBottom: '1px solid var(--color-border)',
  textAlign: 'right',
  color: 'var(--color-text-secondary)',
}
const thLeft: React.CSSProperties = { ...th, textAlign: 'left' }
const td: React.CSSProperties = { padding: '3px 6px', textAlign: 'right', color: 'var(--color-text)' }
const tdLeft: React.CSSProperties = { ...td, textAlign: 'left' }

/**
 * The single suppression decision, shared with MetricsGrid's `degraded` gate: a
 * SCREENING (Cribado) run's PnL and win rate are approximate BY DESIGN and must
 * never render as profitable-and-real. `degraded === (resultClass === 'SCREENING')`
 * is decided once in the component and threaded down, not re-derived here.
 */
const NotMeaningful = () => (
  <span
    title="no significativo"
    style={{ marginLeft: 3, fontSize: 9, fontStyle: 'italic', color: 'var(--color-text-muted)' }}
  >
    n/m
  </span>
)

/** A PnL breakdown cell — colored when trustworthy, suppressed when SCREENING. */
function PnlCell({ value, degraded }: { value: number | undefined; degraded: boolean }) {
  if (degraded) {
    return (
      <td style={{ ...td, color: 'var(--color-neutral)' }}>
        {formatPnl(value)}
        <NotMeaningful />
      </td>
    )
  }
  return <td style={{ ...td, color: pnlTone(value) }}>{formatPnl(value)}</td>
}

/** A win-rate breakdown cell — suppressed when SCREENING (approximate exits). */
function WinRateCell({ value, degraded }: { value: number | undefined; degraded: boolean }) {
  if (degraded) {
    return (
      <td style={{ ...td, color: 'var(--color-neutral)' }}>
        {formatNumber(value, 1)}%
        <NotMeaningful />
      </td>
    )
  }
  return <td style={td}>{formatNumber(value, 1)}%</td>
}

export default function ResultsPanel({ result, onPromote }: ResultsPanelProps) {
  const m = result.metrics || {}
  const executionMode = result.execution_mode || m.execution_mode
  const reportedClass = (result.result_class || m.result_class) as ResultClass | undefined
  const l2Audit = m.l2_experimental_audit
  const isL2 = executionMode === 'nautilus_l2_fill' || l2Audit?.execution_mode === 'nautilus_l2_fill'
  const resultClass = isL2 ? 'EXPERIMENTAL' : reportedClass
  const validationStatus = result.validation_status || m.validation_status
  const gateStatus = result.gate_status || m.gate_status
  const gateMetadata = result.gate_metadata || m.gate_metadata
  const failedGates = gateMetadata?.failed_gates
  const actorWarning = result.actor_plan?.warning || m.actor_plan?.warning
  const meta = !isL2 && resultClass ? RESULT_CLASS_META[resultClass] : null

  const cacheSource = (result.cache_source as string | null | undefined) || null
  const cacheStats = (result.cache_stats as Record<string, unknown> | undefined) || undefined
  const cacheBadge =
    cacheSource && cacheSource !== 'none'
      ? cacheSource === 'nautilus_native'
        ? 'Cribado (cache SCREENING)'
        : `Cache: ${cacheSource}`
      : null

  const degraded = resultClass === 'SCREENING'
  const makerScreening = degraded && m.execution_ignored === 'maker'
  const entrySignalCount = typeof m.entry_signal_count === 'number'
    ? m.entry_signal_count
    : Array.isArray(m.entry_times) ? m.entry_times.length : null

  const handleExportCsv = () => {
    const csv = tradesToCsv((result.trades || []) as TradeRow[], {
      result_class: resultClass,
      execution_mode: executionMode,
    })
    downloadBlob(tradesCsvFilename(result.strategy, resultClass), csv, 'text/csv')
  }
  const handleExportJson = () => {
    const json = metricsToJson(result.metrics || {})
    downloadBlob(`${result.strategy || 'backtest'}_metrics.json`, json, 'application/json')
  }

  const byExitReason = m.by_exit_reason
  const byMarketMode = m.by_market_mode

  return (
    <div style={{ fontFamily: MONO }}>
      {/* ── Trust badges ────────────────────────────────────────────────── */}
      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center', marginBottom: 6 }}>
        {executionMode && <Badge tone={execTone(executionMode)}>{executionMode}</Badge>}
        {resultClass && <Badge tone={CLASS_TONE[resultClass] || 'var(--color-neutral)'}>{resultClass}</Badge>}
        {validationStatus && (
          <Badge
            tone={validationStatus === 'VALIDATED' ? 'var(--color-info)' : 'var(--color-warning)'}
            title="Si el plan de indicadores estuvo completo (sin indicadores aproximados). Esto es sobre el PLAN, no sobre el nivel de confianza del resultado — para eso leé la clase de resultado."
          >
            {`PLAN: ${validationStatus === 'VALIDATED' ? 'COMPLETO' : validationStatus}`}
          </Badge>
        )}
        {cacheBadge && (
          <Badge
            tone="var(--color-info)"
            title={cacheStats ? JSON.stringify(cacheStats, null, 2) : undefined}
          >
            {cacheBadge}
          </Badge>
        )}
      </div>

      {/* ── Result class explainer ──────────────────────────────────────── */}
      {meta && resultClass && (
        <div
          style={{
            padding: '9px 11px',
            borderRadius: 6,
            border: `1px solid ${SEV_COLOR[meta.severity]}`,
          }}
        >
          <div style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 6 }}>
            <Badge tone={SEV_COLOR[meta.severity]}>{resultClass}</Badge>
            <span style={{ color: 'var(--color-text)', fontSize: 12, fontWeight: 'bold' }}>{meta.headline}</span>
          </div>
          <div style={{ color: 'var(--color-text-secondary)', fontSize: 10, lineHeight: 1.55, marginBottom: 5 }}>
            {meta.meaning}
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 3 }}>
            <div style={{ fontSize: 10, lineHeight: 1.5 }}>
              <span style={{ color: 'var(--color-positive)', fontWeight: 'bold' }}>Permitido: </span>
              <span style={{ color: 'var(--color-text-secondary)' }}>{meta.allowed}</span>
            </div>
            <div style={{ fontSize: 10, lineHeight: 1.5 }}>
              <span style={{ color: 'var(--color-negative)', fontWeight: 'bold' }}>Prohibido: </span>
              <span style={{ color: 'var(--color-text-secondary)' }}>{meta.forbidden}</span>
            </div>
          </div>
        </div>
      )}

      {/* ── Doctrine banners ────────────────────────────────────────────── */}
      {resultClass === 'BLOCKED' && (
        <Callout tone="danger">
          Este run está bloqueado{failedGates?.length ? ` — gates que fallaron: ${failedGates.join(', ')}` : ''}. Leé
          los gates que fallaron y arreglá la configuración antes de confiar en nada de acá.
        </Callout>
      )}
      {gateStatus === 'untested' && (
        <Callout tone="warn">
          Los gates de fidelidad nunca se corrieron para este resultado, así que su nivel de confianza no está verificado.
        </Callout>
      )}
      {actorWarning && <Callout tone="warn">{actorWarning}</Callout>}
      {isL2 && <L2AuditPanel audit={l2Audit} />}
      <MakerExecutionPanel
        rule={m.limit_fill_rule}
        requestedRule={result.requested_limit_fill_rule}
        entry={m.limit_entry}
        execution={m.limit_execution}
      />

      {/* ── SCREENING promotion CTA ─────────────────────────────────────── */}
      {degraded && (
        <div
          style={{
            marginTop: 12,
            padding: '9px 11px',
            borderRadius: 6,
            border: '1px solid var(--color-warning)',
          }}
        >
          <div style={{ color: 'var(--color-text)', fontSize: 11, lineHeight: 1.55, marginBottom: 6 }}>
            Esto te dice que la estrategia dispara. No te dice que sea rentable. Volvé a correr con el
            preset Validación para averiguarlo.
          </div>
          <button
            onClick={onPromote}
            style={{
              padding: '6px 12px',
              borderRadius: 4,
              border: 'none',
              background: 'var(--color-focus-ring)',
              color: 'var(--color-bg)',
              fontFamily: MONO,
              fontSize: 11,
              fontWeight: 'bold',
              letterSpacing: '0.05em',
              cursor: 'pointer',
            }}
          >
            Aplicar preset Validación
          </button>
        </div>
      )}

      {/* ── Metrics ─────────────────────────────────────────────────────── */}
      {makerScreening ? (
        <>
          <SectionHeader>SEÑALES DE ENTRADA</SectionHeader>
          <Callout tone="warn">
            <strong>Ejecución maker ignorada</strong>
            <div>{typeof m.execution_note === 'string'
              ? m.execution_note
              : 'Cribado solo evalúa señales. El PnL maker requiere un Replay Nautilus fresco.'}</div>
            <div>{entrySignalCount === null
              ? 'Recuento de señales no disponible'
              : `${entrySignalCount.toLocaleString('es-AR')} señales de entrada`}</div>
          </Callout>
        </>
      ) : (
        <>
          <SectionHeader>MÉTRICAS</SectionHeader>
          <MetricsGrid metrics={m} degraded={degraded} />
        </>
      )}

      {/* ── Equity curve ────────────────────────────────────────────────── */}
      {result.equity_curve && result.equity_curve.length > 1 && (
        <>
          <SectionHeader>CURVA DE EQUITY</SectionHeader>
          <EquityCurveChart equity={result.equity_curve} startingCapital={m.initial_capital} />
        </>
      )}

      {/* ── Execution quality / fidelity ────────────────────────────────── */}
      <ExecutionQualityPanel metrics={m} />

      {/* ── Report text ─────────────────────────────────────────────────── */}
      {result.report_text && (
        <>
          <SectionHeader>REPORTE</SectionHeader>
          <div
            style={{
              padding: '6px 8px',
              borderRadius: 4,
              border: '1px solid var(--color-border)',
              background: 'var(--color-panel-alt)',
              color: 'var(--color-text-muted)',
              fontSize: 10,
              lineHeight: 1.5,
              whiteSpace: 'pre-wrap',
              maxHeight: 200,
              overflowY: 'auto',
            }}
          >
            {result.report_text}
          </div>
        </>
      )}

      {/* ── Export ──────────────────────────────────────────────────────── */}
      <div style={{ display: 'flex', gap: 8, marginTop: 12 }}>
        <button
          onClick={handleExportCsv}
          style={{
            padding: '4px 12px',
            borderRadius: 4,
            border: '1px solid var(--color-focus-ring)',
            background: 'transparent',
            color: 'var(--color-focus-ring)',
            fontFamily: MONO,
            fontSize: 11,
            cursor: 'pointer',
            letterSpacing: '0.05em',
          }}
        >
          CSV de trades
        </button>
        <button
          onClick={handleExportJson}
          style={{
            padding: '4px 12px',
            borderRadius: 4,
            border: '1px solid var(--color-focus-ring)',
            background: 'transparent',
            color: 'var(--color-focus-ring)',
            fontFamily: MONO,
            fontSize: 11,
            cursor: 'pointer',
            letterSpacing: '0.05em',
          }}
        >
          JSON de métricas
        </button>
      </div>

      {/* ── Trades ──────────────────────────────────────────────────────── */}
      <details style={{ marginTop: 14 }}>
        <summary style={{ cursor: 'pointer', userSelect: 'none', color: 'var(--color-text-secondary)', fontSize: 11, letterSpacing: '0.06em' }}>
          TRADES ({result.trades?.length ?? 0})
        </summary>
        {result.trades && result.trades.length > 0 ? (
          <div style={{ height: 440, marginTop: 6 }}>
            <TradesDetailTable trades={result.trades} />
          </div>
        ) : (
          <div style={{ color: 'var(--color-text-muted)', fontSize: 11, padding: '12px 4px', textAlign: 'center' }}>
            Sin trades en este run — la estrategia no abrió ninguna posición en el rango seleccionado.
          </div>
        )}
      </details>

      {/* ── By exit reason ──────────────────────────────────────────────── */}
      {byExitReason && Object.keys(byExitReason).length > 0 && (
        <details style={{ marginTop: 12 }}>
          <summary style={{ cursor: 'pointer', userSelect: 'none', color: 'var(--color-text-secondary)', fontSize: 11, letterSpacing: '0.06em' }}>
            POR MOTIVO DE SALIDA
          </summary>
          <table style={{ width: '100%', borderCollapse: 'collapse', marginTop: 6, fontSize: 11 }}>
            <thead>
              <tr>
                <th style={thLeft}>Motivo</th>
                <th style={th}>Cantidad</th>
                <th style={th}>Win%</th>
                <th style={th}>PnL total</th>
                <th style={th}>PnL prom</th>
              </tr>
            </thead>
            <tbody>
              {(Object.entries(byExitReason) as [string, BreakdownRow][]).map(([reason, row]) => (
                <tr key={reason} style={{ borderBottom: '1px solid var(--color-border-row)' }}>
                  <td style={tdLeft}>{reason}</td>
                  <td style={td}>{row.count}</td>
                  <WinRateCell value={row.win_rate} degraded={degraded} />
                  <PnlCell value={row.total_pnl} degraded={degraded} />
                  <PnlCell value={row.avg_pnl} degraded={degraded} />
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      )}

      {/* ── By market mode ──────────────────────────────────────────────── */}
      {byMarketMode && Object.keys(byMarketMode).length > 0 && (
        <details style={{ marginTop: 12 }}>
          <summary style={{ cursor: 'pointer', userSelect: 'none', color: 'var(--color-text-secondary)', fontSize: 11, letterSpacing: '0.06em' }}>
            POR MODO DE MERCADO
          </summary>
          {(() => {
            const entries = Object.entries(byMarketMode) as [string, BreakdownRow][]
            const hasAvgPnl = entries.some(([, row]) => row.avg_pnl !== undefined)
            return (
              <table style={{ width: '100%', borderCollapse: 'collapse', marginTop: 6, fontSize: 11 }}>
                <thead>
                  <tr>
                    <th style={thLeft}>Modo</th>
                    <th style={th}>Trades</th>
                    <th style={th}>Win%</th>
                    <th style={th}>PnL total</th>
                    {hasAvgPnl && <th style={th}>PnL prom</th>}
                  </tr>
                </thead>
                <tbody>
                  {entries.map(([mode, row]) => (
                    <tr key={mode} style={{ borderBottom: '1px solid var(--color-border-row)' }}>
                      <td style={tdLeft}>{mode}</td>
                      <td style={td}>{row.trades}</td>
                      <WinRateCell value={row.win_rate} degraded={degraded} />
                      <PnlCell value={row.total_pnl} degraded={degraded} />
                      {hasAvgPnl && <PnlCell value={row.avg_pnl} degraded={degraded} />}
                    </tr>
                  ))}
                </tbody>
              </table>
            )
          })()}
        </details>
      )}
    </div>
  )
}
