import { useEffect, useRef, useState } from 'react'
import { useGeneratorStore } from '../../hooks/useGenerator'
import { playGeneratorDoneSound } from '../../utils/generatorSound'
import { formatNumber } from '../../utils/format'
import './ProgressPanel.css'
import HelpPopover from './HelpPopover'
import { resolveRunStatus } from './runStatus'
import { totalRejections } from './minNotional'

// ── Constantes de estado ──────────────────────────────────────────────────────

const ACTIVE_STATES = new Set(['started', 'pending', 'in_progress', 'running', 'generating', 'backtesting'])
const ALERT_STATES = new Set(['completed', 'failed', 'error'])

const STATUS_COLOR = {
  started:     'var(--color-text-secondary)',
  generating:  'var(--color-text-secondary)',
  backtesting: 'var(--color-info)',
  paused:      'var(--color-warning)',
  completed:   'var(--color-positive)',
  stopped:     'var(--color-warning)',
  failed:      'var(--color-negative)',
  error:       'var(--color-negative)',
  idle:        'var(--color-neutral)',
}

const STATUS_BG = {
  started:     'var(--color-panel-alt)',
  generating:  'var(--color-panel-alt)',
  backtesting: 'var(--color-panel-alt)',
  paused:      'var(--color-panel-alt)',
  completed:   'var(--color-panel-alt)',
  stopped:     'var(--color-panel-alt)',
  failed:      'var(--color-panel-alt)',
  error:       'var(--color-panel-alt)',
  idle:        'var(--color-panel-alt)',
}

const STATUS_LABEL = {
  started:     'INICIANDO',
  generating:  'GENERANDO',
  backtesting: 'BACKTESTING',
  paused:      'PAUSADO',
  completed:   'COMPLETADO',
  stopped:     'DETENIDO',
  failed:      'ERROR',
  error:       'ERROR',
  idle:        'IDLE',
}

// ── CSS keyframes (inyectadas una sola vez) ───────────────────────────────────

const KEYFRAMES = `
  @keyframes rtb-shimmer {
    0%   { transform: translateX(-150%); }
    100% { transform: translateX(400%); }
  }
  @keyframes rtb-pulse-dot {
    0%, 100% { opacity: 1; transform: scale(1); }
    50%       { opacity: 0.35; transform: scale(0.65); }
  }
  @keyframes rtb-fade-in {
    from { opacity: 0; transform: translateY(5px); }
    to   { opacity: 1; transform: translateY(0); }
  }
  @keyframes rtb-blink {
    0%, 100% { opacity: 1; }
    50%       { opacity: 0.25; }
  }
  @keyframes rtb-tick {
    from { opacity: 0.5; transform: scale(1.1); }
    to   { opacity: 1;   transform: scale(1); }
  }
  @keyframes rtb-appear {
    from { opacity: 0; transform: scale(0.92); }
    to   { opacity: 1; transform: scale(1); }
  }
`

// ── Helpers ───────────────────────────────────────────────────────────────────

function fmtSeconds(s) {
  if (!s || s <= 0) return '0s'
  const h   = Math.floor(s / 3600)
  const m   = Math.floor((s % 3600) / 60)
  const sec = Math.round(s % 60)
  if (h > 0) return `${h}h ${m}m ${sec}s`
  if (m === 0) return `${sec}s`
  return `${m}m ${sec}s`
}

function fmtNum(n) {
  return (n ?? 0).toLocaleString('es-AR')
}

// Detecta fase para el modo manual basado en status + current_strategy del WS
// Retorna: 'loading' | 'warming' | 'backtesting' | 'done'
function detectManualPhase(status, currentStrategy) {
  if (status === 'completed' || status === 'stopped') return 'done'
  if (status === 'error') return 'error'
  const cs = (currentStrategy || '').toLowerCase()
  if (
    status === 'backtesting' ||
    cs.includes('testeando') ||
    cs.includes('testing') ||
    cs.includes('backtest')
  ) return 'backtesting'
  if (
    cs.includes('calentando') ||
    cs.includes('warm') ||
    cs.includes('iniciando') ||
    cs.includes('indicator')
  ) return 'warming'
  return 'loading'
}

// ── Subcomponentes compartidos ────────────────────────────────────────────────

// Barra shimmer animada (indeterminada)
function ShimmerBar({ color = 'var(--color-info)', speed = '1.5s', height = 10 }) {
  return (
    <div style={{
      background: 'var(--color-panel-alt)',
      borderRadius: 4,
      height,
      overflow: 'hidden',
      position: 'relative',
      marginBottom: 10,
    }}>
      <div style={{
        position: 'absolute',
        top: 0, left: 0,
        height: '100%',
        width: '45%',
        background: `linear-gradient(90deg, transparent 0%, color-mix(in srgb, ${color} 60%, transparent) 35%, ${color} 50%, color-mix(in srgb, ${color} 60%, transparent) 65%, transparent 100%)`,
        animation: `rtb-shimmer ${speed} ease-in-out infinite`,
      }} />
    </div>
  )
}

// Barra determinada
function ProgressBar({ pct, color, height = 10, label = '' }) {
  return (
    <div style={{ background: 'var(--color-panel-alt)', borderRadius: 4, height, overflow: 'hidden', marginBottom: 10, position: 'relative' }}>
      <div style={{
        height: '100%',
        width: `${Math.min(Math.max(pct, 0), 100)}%`,
        background: color,
        borderRadius: 4,
        transition: 'width 0.5s ease',
      }} />
      {label && (
        <div style={{
          position: 'absolute',
          inset: 0,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          color: 'var(--color-panel-alt)',
          fontSize: 10,
          fontWeight: 900,
          letterSpacing: '0.18em',
          textShadow: '0 1px 0 var(--color-text), 0 0 6px var(--color-text)',
          pointerEvents: 'none',
        }}>
          {label}
        </div>
      )}
    </div>
  )
}

// Cronómetro grande HH:MM:SS
function BigClock({ elapsed, color = 'var(--color-positive)', dim = false }) {
  const h  = Math.floor(elapsed / 3600)
  const m  = Math.floor((elapsed % 3600) / 60)
  const s  = elapsed % 60
  const mm = String(m).padStart(2, '0')
  const ss = String(s).padStart(2, '0')
  const colon = { color: dim ? 'var(--color-neutral)' : 'var(--color-text-secondary)', fontSize: 26, margin: '0 1px' }

  return (
    <div style={{
      fontFamily: 'JetBrains Mono, monospace',
      fontSize: 38,
      fontWeight: 'bold',
      letterSpacing: '0.04em',
      color: dim ? 'var(--color-text-secondary)' : color,
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      animation: 'rtb-tick 0.12s ease',
    }}>
      {h > 0 && <><span>{String(h).padStart(2,'0')}</span><span style={colon}>:</span></>}
      <span>{mm}</span>
      <span style={colon}>:</span>
      <span key={s} style={{ animation: 'rtb-tick 0.12s ease', display: 'inline-block' }}>{ss}</span>
    </div>
  )
}

// LED pulsante
function Led({ color, pulse = false }) {
  return (
    <div style={{
      width: 8, height: 8,
      borderRadius: '50%',
      background: color,
      boxShadow: pulse ? `0 0 7px ${color}` : 'none',
      animation: pulse ? 'rtb-pulse-dot 1s ease-in-out infinite' : 'none',
      flexShrink: 0,
    }} />
  )
}

// Badge de estado
function StatusBadge({ status, localized = false }) {
  return (
    <div style={{
      padding: '2px 10px',
      borderRadius: 4,
      fontSize: 10,
      fontWeight: 'bold',
      letterSpacing: '0.08em',
      background: STATUS_BG[status] || 'var(--color-panel-alt)',
      color: STATUS_COLOR[status] || 'var(--color-neutral)',
    }}>
      {localized ? resolveRunStatus({ status }).label : STATUS_LABEL[status] || status.toUpperCase()}
    </div>
  )
}

// Fila de stats genérica
function StatsRow({ items }) {
  return (
    <div className="gen-auto-kpis" style={{ display: 'flex', gap: 6, marginBottom: 8 }}>
      {items.map(({ val, label, color }) => (
        <div key={label} style={{
          background: 'var(--color-surface-2)',
          borderRadius: 4,
          padding: '5px 8px',
          textAlign: 'center',
          flex: 1,
        }}>
          <div style={{ color: color || 'var(--color-text)', fontWeight: 'bold', fontSize: 16 }}>{val}</div>
          <div style={{ color: 'var(--color-text-secondary)', fontSize: 9, marginTop: 2, letterSpacing: '0.04em' }}>{label}</div>
        </div>
      ))}
    </div>
  )
}

// ── PhaseTracker — fases visuales para cualquier modo ────────────────────────
// phases: [{ id, icon, label }]
// active: id de la fase actualmente activa (null = todas pendientes, 'done' = todas completadas)

function PhaseTracker({ phases, active }) {
  const doneAll = active === 'done' || active === 'error'
  const activeIdx = doneAll ? phases.length : phases.findIndex(p => p.id === active)

  return (
    <div style={{ display: 'flex', alignItems: 'center', gap: 0, marginBottom: 12 }}>
      {phases.map((p, i) => {
        const isDone   = i < activeIdx
        const isCur    = i === activeIdx && !doneAll

        const circleColor = isDone || doneAll ? 'var(--color-positive)' : isCur ? 'var(--color-info)' : 'var(--color-neutral)'
        const circleBg    = isDone || doneAll ? 'var(--color-panel-alt)' : isCur ? 'var(--color-surface-2)' : 'var(--color-panel-alt)'
        const textColor   = isDone || doneAll ? 'var(--color-positive)' : isCur ? 'var(--color-text)' : 'var(--color-text-secondary)'
        const lineColor   = (isDone || doneAll) && i < phases.length - 1
          ? 'var(--color-positive)' : 'var(--color-panel-alt)'

        return (
          <div key={p.id} style={{ display: 'flex', alignItems: 'center', flex: 1 }}>
            <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', flexShrink: 0 }}>
              <div style={{
                width: 28, height: 28,
                borderRadius: '50%',
                background: circleBg,
                border: `2px solid ${circleColor}`,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                fontSize: 12,
                color: circleColor,
                animation: isCur ? 'rtb-pulse-dot 1.1s ease-in-out infinite' : 'none',
                transition: 'border-color 0.3s, background 0.3s',
              }}>
                {isDone || doneAll ? '✓' : p.icon}
              </div>
              <div style={{
                fontSize: 9,
                color: textColor,
                marginTop: 3,
                textAlign: 'center',
                whiteSpace: 'nowrap',
                fontWeight: isCur ? 'bold' : 'normal',
              }}>
                {p.label}
              </div>
            </div>
            {i < phases.length - 1 && (
              <div style={{
                flex: 1,
                height: 2,
                background: lineColor,
                marginBottom: 16,
                transition: 'background 0.4s',
              }} />
            )}
          </div>
        )
      })}
    </div>
  )
}

// ── Panel contenedor compartido ───────────────────────────────────────────────

function RunPanel({ title, status, runId, runType, elapsed, children }) {
  const { stopRun, pauseRun, resumeRun } = useGeneratorStore()
  const active = ACTIVE_STATES.has(status) || status === 'paused'
  const isActive    = ACTIVE_STATES.has(status)
  const isCompleted = status === 'completed'
  const isError     = status === 'error'
  const isStopped   = status === 'stopped'

  const ledColor = isCompleted ? 'var(--color-positive)'
    : isError ? 'var(--color-negative)'
    : isStopped ? 'var(--color-warning)'
    : 'var(--color-info)'

  const borderColor = isCompleted ? 'var(--color-positive)'
    : isError ? 'var(--color-negative)'
    : isStopped ? 'var(--color-warning)'
    : 'var(--color-info)'

  return (
    <div className="gen-live-card gen-live-header">
      <style>{KEYFRAMES}</style>

      {/* Header */}
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <Led color={ledColor} pulse={isActive} />
          <span style={{ fontWeight: 'bold', color: 'var(--color-text)', fontSize: 12, letterSpacing: '0.07em' }}>
            {title}
          </span>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
          {runId && (
            <span style={{ fontSize: 12, color: 'var(--secondary)', marginRight: 4 }}>{runId}</span>
          )}
          <StatusBadge status={status} />
        </div>
      </div>

      <div className="gen-live-header-meta"><span>Carril: {runType || '—'}</span><span>Transcurrido: {fmtSeconds(elapsed)}</span></div>
      {active && <div className="gen-live-controls">
        <button type="button" disabled={runType !== 'llm' || !ACTIVE_STATES.has(status)} onClick={pauseRun}>Pausar</button>
        <button type="button" disabled={runType !== 'llm' || status !== 'paused'} onClick={resumeRun}>Reanudar</button>
        <button type="button" disabled={!active} onClick={stopRun}>Detener</button>
      </div>}
      {children}
    </div>
  )
}

// ═══════════════════════════════════════════════════════════════════════════════
// MODO MANUAL
// ═══════════════════════════════════════════════════════════════════════════════

const MANUAL_PHASES = [
  { id: 'loading',     icon: '⬇',  label: 'Cargando datos'   },
  { id: 'warming',     icon: '⚡',  label: 'Calentando'       },
  { id: 'backtesting', icon: '▶',  label: 'Backtest'         },
  { id: 'done',        icon: '✓',  label: 'DONE'             },
]

function ManualPanel({ status, progress, elapsed }) {
  const isActive = ACTIVE_STATES.has(status)
  const p = progress || {}
  const phase = detectManualPhase(status, p.current_strategy)

  const total  = p.total_strategies ?? p.total_tested ?? 1
  const tested = p.tested ?? p.total_tested ?? 0
  const passed = p.passed ?? p.total_passed ?? 0
  const failed = p.failed ?? p.total_failed ?? 0
  const pct    = total > 0 ? Math.round((tested / total) * 100) : (status === 'completed' ? 100 : 0)

  // Mensaje de actividad según fase
  const activityMsg = isActive ? {
    loading:     'Cargando aggTrades desde disco...',
    warming:     'Calentando indicadores y contexto...',
    backtesting: `Backtesting: ${p.current_strategy || '...'}`,
  }[phase] : null

  // Color de la barra según estado final
  const barColor = status === 'completed' ? 'var(--color-positive)'
    : status === 'error'   ? 'var(--color-negative)'
    : status === 'stopped' ? 'var(--color-warning)'
    : 'var(--color-positive)'

  return (
    <>
      {/* Cronómetro */}
      <div style={{ textAlign: 'center', marginBottom: 12 }}>
        <BigClock elapsed={elapsed} color="var(--color-positive)" dim={!isActive && status !== 'completed'} />
        <div style={{ fontSize: 9, color: 'var(--color-neutral)', marginTop: 2, letterSpacing: '0.06em' }}>
          TIEMPO TRANSCURRIDO
        </div>
      </div>

      {/* Barra */}
      {isActive
        ? <ShimmerBar color="var(--color-positive)" speed="1.4s" height={12} />
        : <ProgressBar pct={pct} color={barColor} height={12} label={status === 'completed' ? 'DONE' : ''} />
      }

      {/* Fases */}
      <PhaseTracker phases={MANUAL_PHASES} active={phase} />

      {/* Mensaje de actividad — solo mientras corre */}
      {activityMsg && (
        <div style={{
          background: 'var(--color-panel-alt)',
          border: '1px solid var(--color-border)',
          borderRadius: 6,
          padding: '7px 12px',
          marginBottom: 10,
          display: 'flex',
          alignItems: 'center',
          gap: 8,
          animation: 'rtb-appear 0.2s ease',
        }}>
          <div style={{
            width: 5, height: 5,
            borderRadius: '50%',
            background: 'var(--color-info)',
            flexShrink: 0,
            animation: 'rtb-blink 0.9s ease-in-out infinite',
          }} />
          <div style={{ color: 'var(--color-text)', fontSize: 11, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {activityMsg}
          </div>
        </div>
      )}

      {/* Banner "Resultados listos" — solo cuando completed */}
      {status === 'completed' && (
        <div style={{
          background: 'var(--color-panel-alt)',
          border: '1px solid var(--color-positive)',
          borderRadius: 6,
          padding: '8px 14px',
          marginBottom: 10,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          animation: 'rtb-appear 0.3s ease',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ color: 'var(--color-positive)', fontSize: 14 }}>✓</span>
            <span style={{ color: 'var(--color-positive)', fontSize: 11, fontWeight: 'bold' }}>
              Backtest completado — resultados listos
            </span>
          </div>
          <span style={{ color: 'var(--color-text-secondary)', fontSize: 10 }}>
            {fmtSeconds(elapsed)}
          </span>
        </div>
      )}

      {/* Banner "Detenido" */}
      {status === 'stopped' && (
        <div style={{
          background: 'var(--color-panel-alt)',
          border: '1px solid var(--color-warning)',
          borderRadius: 6,
          padding: '7px 12px',
          marginBottom: 10,
          color: 'var(--color-warning)',
          fontSize: 11,
          animation: 'rtb-appear 0.2s ease',
        }}>
          Run detenido manualmente
        </div>
      )}

      {/* Métricas */}
      <StatsRow items={[
        { val: fmtNum(total),  label: 'TOTAL',     color: 'var(--color-text-secondary)' },
        { val: fmtNum(tested), label: 'TESTEADAS', color: 'var(--color-neutral)' },
        { val: fmtNum(passed), label: 'PASARON',   color: 'var(--color-positive)' },
        { val: fmtNum(failed), label: 'FALLARON',  color: 'var(--color-neutral)' },
      ]} />

      {/* Error */}
      {p.error_message && <ErrorBox msg={p.error_message} />}
    </>
  )
}

// ═══════════════════════════════════════════════════════════════════════════════
// MODO AUTO
// ═══════════════════════════════════════════════════════════════════════════════

const AUTO_PHASES = [
  { id: 'generating',  icon: '⚙', label: 'Generando estrategias' },
  { id: 'backtesting', icon: '▶', label: 'Backtesting'           },
  { id: 'ranking',     icon: '★', label: 'Ranking / fitness'     },
]

// Detecta la fase del modo auto
function detectAutoPhase(status) {
  if (status === 'completed' || status === 'stopped') return 'done'
  if (status === 'error') return 'error'
  if (status === 'backtesting') return 'backtesting'
  // 'generating' con total>0 ya tiene estrategias → backtesting inminente
  return 'generating'
}

function AutoPanel({ status, progress, elapsed }: { status?: any; progress?: any; elapsed?: any }) {
  const isActive = ACTIVE_STATES.has(status)
  const p = progress || {}
  const phase = detectAutoPhase(status)

  const total     = p.total_strategies || 0
  const tested    = p.tested  || 0
  const passed    = p.passed  || 0
  const failed    = p.failed  || 0
  const remaining = p.estimated_remaining_seconds || 0
  const pct       = total > 0 ? Math.round((tested / total) * 100) : (status === 'completed' ? 100 : 0)

  const barColor = status === 'completed' ? 'var(--color-positive)'
    : status === 'error'   ? 'var(--color-negative)'
    : status === 'stopped' ? 'var(--color-warning)'
    : 'var(--color-info)'

  // Mensaje descriptivo
  const currentName = p.current_strategy || ''
  const activityMsg = isActive
    ? (status === 'generating' && total === 0
        ? 'Generando combinaciones de estrategias...'
        : currentName
          ? `Testeando: ${currentName}`
          : 'Preparando backtest...')
    : null

  return (
    <>
      {/* Cronómetro + % en la misma fila */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 }}>
        <BigClock elapsed={elapsed} color="var(--color-info)" dim={!isActive && status !== 'completed'} />
        {total > 0 && (
          <div style={{ textAlign: 'right' }}>
            <div style={{ fontSize: 28, fontWeight: 'bold', color: 'var(--color-text)', fontFamily: 'JetBrains Mono, monospace' }}>
              {pct}%
            </div>
            <div style={{ fontSize: 9, color: 'var(--color-neutral)', letterSpacing: '0.05em' }}>PROGRESO</div>
          </div>
        )}
      </div>

      {/* Barra */}
      {isActive && total === 0
        ? <ShimmerBar color="var(--color-info)" speed="1.6s" height={10} />
        : <ProgressBar pct={pct} color={barColor} height={10} label={status === 'completed' ? 'DONE' : ''} />
      }

      {/* Info debajo de la barra */}
      <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 10, color: 'var(--color-text-secondary)', marginBottom: 10 }}>
        <span>{tested}/{total} estrategias</span>
        {remaining > 0 && isActive && <span>~{fmtSeconds(remaining)} restantes</span>}
      </div>

      {/* Fases */}
      <PhaseTracker phases={AUTO_PHASES} active={phase} />

      {/* Mensaje de actividad */}
      {activityMsg && (
        <div style={{
          background: 'var(--color-panel-alt)',
          border: '1px solid var(--color-border)',
          borderRadius: 6,
          padding: '7px 12px',
          marginBottom: 10,
          display: 'flex',
          alignItems: 'center',
          gap: 8,
        }}>
          <div style={{
            width: 5, height: 5,
            borderRadius: '50%',
            background: 'var(--color-text)',
            flexShrink: 0,
            animation: 'rtb-blink 0.9s ease-in-out infinite',
          }} />
          <div style={{ color: 'var(--color-text-secondary)', fontSize: 11, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {activityMsg}
          </div>
        </div>
      )}

      {/* Banner completado */}
      {status === 'completed' && (
        <div style={{
          background: 'var(--color-panel-alt)', border: '1px solid var(--color-positive)', borderRadius: 6,
          padding: '8px 14px', marginBottom: 10,
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          animation: 'rtb-appear 0.3s ease',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ color: 'var(--color-positive)', fontSize: 14 }}>✓</span>
            <span style={{ color: 'var(--color-positive)', fontSize: 11, fontWeight: 'bold' }}>
              {passed} de {total} estrategias pasaron los filtros
            </span>
          </div>
          <span style={{ color: 'var(--color-text-secondary)', fontSize: 10 }}>{fmtSeconds(elapsed)}</span>
        </div>
      )}

      {/* Stats */}
      <StatsRow items={[
        { val: fmtNum(total),  label: 'GENERADAS', color: 'var(--color-text-secondary)' },
        { val: fmtNum(tested), label: 'TESTEADAS', color: 'var(--color-neutral)' },
        { val: fmtNum(passed), label: 'PASARON',   color: 'var(--color-positive)' },
        { val: fmtNum(failed), label: 'FALLARON',  color: 'var(--color-neutral)' },
      ]} />

      {/* Error */}
      {p.error_message && <ErrorBox msg={p.error_message} />}
    </>
  )
}

// AUTO live is isolated from the shared manual/classic panel and its controls.
function AutoLiveView({ status, progress, elapsed, runId, children }: any) {
  const { stopRun, allResults, selectedRunId } = useGeneratorStore()
  const p = progress || {}
  const active = ACTIVE_STATES.has(status) || status === 'paused'
  const total = p.total_strategies ?? null
  const tested = p.tested ?? null
  const passed = p.passed ?? null
  const failed = p.failed ?? null
  const inconsistent = tested != null && tested > 0 && (total == null || total < tested)
  const pct = !inconsistent && total != null && tested != null && total > 0 ? Math.round(tested / total * 100) : null
  const terminal = status === 'completed' || status === 'stopped'
  const rows = terminal && selectedRunId === runId ? allResults : []
  const rejectionTotal = totalRejections(rows)
  const phase = status === 'backtesting' || tested > 0 ? 1 : 0
  const labels = ['Generando estrategias', 'Backtesting', 'Ranking / fitness']
  const fmt = (v: any, digits = 2) => v == null ? '—' : formatNumber(v, digits)
  const configLabels = ['Universo', 'Dirección', 'Timeframes', 'Modos de mercado', 'Salidas', 'Tamaño de posición', 'Ventana y capital', 'Modo de backtest', 'Filtros de fitness']
  return <div className="auto-live">
    <section className="auto-live-panel auto-live-header" aria-label="Estado de la corrida">
      <strong>GENERADOR AUTO</strong><span>{runId}</span><StatusBadge status={status} localized />
      <span>Transcurrido: {fmtSeconds(elapsed)}</span>
      {active && <div className="auto-live-controls">
        <button type="button" onClick={stopRun}>Detener</button>
      </div>}
    </section>
    <section className="auto-live-panel">
      <div className="auto-live-title"><strong>Etapas de la búsqueda</strong><span>Estado inferido<HelpPopover label="Ayuda: Estado inferido">Estado inferido del progreso recibido</HelpPopover></span><span>Último evento: Sin datos · requiere backend</span></div>
      <div className="auto-live-hero">
        <div><span>Progreso · testeadas / generadas</span><div className="auto-live-count">{inconsistent ? `${fmtNum(tested)} testeadas` : `${tested == null ? '—' : fmtNum(tested)} de ${total == null ? '—' : fmtNum(total)} estrategias · ${pct == null ? '—' : fmtNum(pct) + '%'}`}</div>
          {inconsistent && <p>Generadas: {total == null || total === 0 ? 'Sin datos · requiere backend' : fmtNum(total)}</p>}
          <div className="auto-live-bar" role="progressbar" aria-label="Estrategias testeadas" aria-valuemin={0} aria-valuemax={total != null && total > 0 ? total : 1} aria-valuenow={pct == null ? undefined : Math.min(tested, total)}><div style={{ width: `${Math.min(100, Math.max(0, pct ?? 0))}%` }} /></div>
          <p>{active ? (p.current_strategy ? `Testeando: ${p.current_strategy}` : status === 'generating' && !total ? 'Generando combinaciones de estrategias...' : 'Preparando backtest...') : status === 'completed' ? `${passed ?? '—'} de ${tested ?? '—'} testeadas pasaron los filtros` : status === 'stopped' ? 'Run detenido manualmente' : ''}</p>
          {active && p.estimated_remaining_seconds > 0 && <p>~{fmtSeconds(p.estimated_remaining_seconds)} restantes</p>}
          <div className="auto-live-breakdown"><div>Pasaron <strong>{passed == null ? '—' : fmtNum(passed)}</strong></div><div>Fallaron <strong>{failed == null ? '—' : fmtNum(failed)}</strong></div></div>
        </div>
        <ol className="auto-live-track">{labels.map((label, index) => <li key={label} className={index === phase && active ? 'current' : ''}><span>{index + 1}</span><div><strong>{label}</strong><small>{index < phase ? 'Completada · inferida' : index === phase && active ? 'En curso · inferida' : 'No disponible'} · Sin datos · requiere backend<HelpPopover label={`Ayuda: Estado de ${label}`}>{index < phase ? 'Completada (inferida)' : index === phase && active ? 'En curso (inferida)' : 'Estado no disponible'} · Sin datos · requiere backend</HelpPopover></small></div></li>)}</ol>
      </div>
      {p.error_message && <ErrorBox msg={p.error_message} />}
    </section>
    <section className="auto-live-panel"><div className="auto-live-title"><strong>Configuración de esta corrida</strong><span>Solo lectura</span></div><div className="auto-live-config">{configLabels.map(label => <div key={label}><span>{label}</span><small>{label === 'Ventana y capital' && (p.date_from || p.date_to) ? `${p.date_from || '—'} → ${p.date_to || '—'}` : label === 'Modo de backtest' && p.backtest_mode ? p.backtest_mode : 'Sin datos · requiere backend'}</small></div>)}</div></section>
    <section className="auto-live-panel auto-live-results">{rejectionTotal != null && <p>Entradas rechazadas por mínimo nocional: {rejectionTotal.toLocaleString('es-AR')}</p>}<div className="auto-live-title"><strong>Estrategias evaluadas</strong><span>Cribado aprox. · no es aprobación · Replay Nautilus separado</span>{terminal && <a href="?tab=results" onClick={event => { const tab = document.getElementById('gen-tab-results'); if (tab) { event.preventDefault(); tab.click() } }}>Ver en Resultados →</a>}</div>
      <div className="auto-live-scroll"><table style={{ fontFamily: 'system-ui, sans-serif', fontSize: 13 }}><thead><tr>{['Estrategia', 'Dirección', 'PF aprox.', 'WR aprox.', 'Max DD aprox.', 'Trades aprox.', 'Ret/DD aprox.', 'Stag aprox.', 'Fitness aprox.'].map(h => <th key={h}>{h}</th>)}</tr></thead><tbody>
        {rows.length ? rows.map((row: any, i: number) => { const screening = row.result_class === 'SCREENING' || row.used_cache === true || row.used_cache === 1; const metric = (value: any, digits = 2) => screening ? fmt(value, digits) : '—'; const noTrades = screening && (row.total_trades == null || row.total_trades === 0); const tradeMetric = (value: any, digits = 2) => noTrades ? <span title="sin trades" aria-label="sin trades">—</span> : metric(value, digits); return <tr key={row.strategy_id || i}><td>{row.strategy_name || '—'}</td><td>{row.direction || '—'}</td><td>{tradeMetric(row.profit_factor)}</td><td>{tradeMetric(row.win_rate, 1)}</td><td>{tradeMetric(row.max_drawdown_pct, 1)}</td><td>{metric(row.total_trades, 0)}</td><td>{tradeMetric(row.ret_dd_ratio)}</td><td>{tradeMetric(row.stagnation_pct, 1)}</td><td>{metric(row.fitness_score, 3)}</td></tr> }) : <tr><td colSpan={9} className="auto-live-empty">{active ? 'Los resultados se cargan al terminar la corrida' : 'Sin resultados disponibles'}</td></tr>}
      </tbody></table></div>
    </section>
    <p className="auto-live-requires">Historial de eventos: Sin datos · requiere backend<HelpPopover label="Ayuda: Historial de eventos">Historial de eventos · heartbeat · duración de etapas: Sin datos · requiere backend</HelpPopover></p>{children}
  </div>
}

// ═══════════════════════════════════════════════════════════════════════════════
// MODO LLM
// ═══════════════════════════════════════════════════════════════════════════════

const LLM_PHASES = [
  { id: 'prompt',  icon: '✦', label: 'Diseñando'       },
  { id: 'backtest', icon: '▶', label: 'Backtesting'    },
  { id: 'fitness', icon: '★',  label: 'Evaluando'      },
]

function LLMPanel({ status, progress, elapsed }) {
  const isActive = ACTIVE_STATES.has(status)
  const p = progress || {}

  const total   = p.total_strategies || 0   // iteraciones
  const tested  = p.tested  || 0
  const passed  = p.passed  || 0
  const failed  = p.failed  || 0
  const remaining = p.estimated_remaining_seconds || 0
  const pct = total > 0 ? Math.round((tested / total) * 100) : (status === 'completed' ? 100 : 0)

  // Fase LLM: cuando hay current_strategy es que está backtesting
  const currentName = p.current_strategy || ''
  const llmPhase = (status === 'completed' || status === 'stopped') ? 'done'
    : status === 'error' ? 'error'
    : (status === 'backtesting' || currentName) ? 'backtest'
    : 'prompt'

  const barColor = status === 'completed' ? 'var(--color-positive)'
    : status === 'error'   ? 'var(--color-negative)'
    : status === 'stopped' ? 'var(--color-warning)'
    : 'var(--color-info)'

  const activityMsg = isActive
    ? (currentName ? `Iteración: ${currentName}` : 'Generando estrategia con LLM...')
    : null

  return (
    <>
      {/* Cronómetro + iteraciones */}
      <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginBottom: 10 }}>
        <BigClock elapsed={elapsed} color="var(--color-info)" dim={!isActive && status !== 'completed'} />
        <div style={{ textAlign: 'right' }}>
          <div style={{ fontSize: 22, fontWeight: 'bold', color: 'var(--color-text)', fontFamily: 'JetBrains Mono, monospace' }}>
            {tested}<span style={{ color: 'var(--color-text-secondary)', fontSize: 14 }}>/{total || '?'}</span>
          </div>
          <div style={{ fontSize: 9, color: 'var(--color-neutral)', letterSpacing: '0.05em' }}>ITERACIONES</div>
        </div>
      </div>

      {/* Barra */}
      {isActive && total === 0
        ? <ShimmerBar color="var(--color-info)" speed="1.6s" height={10} />
        : <ProgressBar pct={pct} color={barColor} height={10} label={status === 'completed' ? 'DONE' : ''} />
      }

      {remaining > 0 && isActive && (
        <div style={{ fontSize: 10, color: 'var(--color-text-secondary)', marginBottom: 8, textAlign: 'right' }}>
          ~{fmtSeconds(remaining)} restantes
        </div>
      )}

      {/* Fases */}
      <PhaseTracker phases={LLM_PHASES} active={llmPhase} />

      {/* Mensaje de actividad */}
      {activityMsg && (
        <div style={{
          background: 'var(--color-panel-alt)',
          border: '1px solid var(--color-border)',
          borderRadius: 6,
          padding: '7px 12px',
          marginBottom: 10,
          display: 'flex',
          alignItems: 'center',
          gap: 8,
        }}>
          <div style={{
            width: 5, height: 5,
            borderRadius: '50%',
            background: 'var(--color-info)',
            flexShrink: 0,
            animation: 'rtb-blink 0.9s ease-in-out infinite',
          }} />
          <div style={{ color: 'var(--color-text)', fontSize: 11, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {activityMsg}
          </div>
        </div>
      )}

      {/* Banner completado LLM */}
      {status === 'completed' && (
        <div style={{
          background: 'var(--color-panel-alt)', border: '1px solid var(--color-border-strong)', borderRadius: 6,
          padding: '8px 14px', marginBottom: 10,
          display: 'flex', alignItems: 'center', justifyContent: 'space-between',
          animation: 'rtb-appear 0.3s ease',
        }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ color: 'var(--color-info)', fontSize: 14 }}>✓</span>
            <span style={{ color: 'var(--color-text)', fontSize: 11, fontWeight: 'bold' }}>
              {p.stop_reason === 'repeated_abstention' || p.terminal_reason === 'repeated_abstention'
                ? 'Detenido por abstenciones consecutivas'
                : `Run LLM completado — ${passed} estrategias pasaron`}
            </span>
          </div>
          <span style={{ color: 'var(--color-text-secondary)', fontSize: 10 }}>{fmtSeconds(elapsed)}</span>
        </div>
      )}

      {/* Stats LLM */}
      <StatsRow items={[
        { val: fmtNum(total),  label: 'ITERS',    color: 'var(--color-text-secondary)' },
        { val: fmtNum(tested), label: 'TESTEADAS', color: 'var(--color-neutral)' },
        { val: fmtNum(passed), label: 'PASARON',   color: 'var(--color-positive)' },
        { val: fmtNum(failed), label: 'FALLARON',  color: 'var(--color-neutral)' },
      ]} />

      {!isActive && !progress && (
        <div style={{ fontSize: 10, color: 'var(--color-text-secondary)', marginTop: 2 }}>
          Run LLM en curso — ver detalles en el panel de iteraciones
        </div>
      )}

      {p.error_message && <ErrorBox msg={p.error_message} />}
    </>
  )
}

// ── ErrorBox ──────────────────────────────────────────────────────────────────

function ErrorBox({ msg }) {
  return (
    <div style={{
      background: 'var(--color-panel-alt)',
      border: '1px solid var(--color-negative)',
      borderRadius: 4,
      padding: '5px 10px',
      color: 'var(--color-negative)',
      fontSize: 11,
      marginTop: 6,
    }}>
      {msg}
    </div>
  )
}

// ═══════════════════════════════════════════════════════════════════════════════
// COMPONENTE PRINCIPAL
// ═══════════════════════════════════════════════════════════════════════════════

export default function ProgressPanel({ children = null, terminalElapsedSeconds = null }: { children?: React.ReactNode; terminalElapsedSeconds?: number | null }) {
  const { status, progress, runId, runType } = useGeneratorStore()
  const notificationSoundEnabled = useGeneratorStore((s) => s.config.notification_sound_enabled)
  // NOTA (FIX 4 / R4 #6): el bridge store.generatorProgress -> syncProgress
  // vive ahora en useGeneratorProgressSync, montado siempre en App.tsx, para
  // que el progreso avance aunque este panel no esté montado (navegación
  // fuera de /generator durante un run). No duplicar el bridge acá.

  // ── Cronómetro client-side ────────────────────────────────────────────────
  // Calculamos elapsed contra un ancla absoluta (Date.now() - startedAtMs) en
  // lugar de acumular +1 por tick. El navegador throttlea setInterval cuando
  // la pestaña está en background (hasta 1 vez/minuto), así que un timer
  // acumulativo se atrasa proporcionalmente. Con ancla absoluta, cada tick
  // recupera el tiempo real exacto sin importar cuántos ticks se perdieron.
  const [localElapsed, setLocalElapsed] = useState(0)
  const timerRef     = useRef(null)
  const startedAtRef = useRef(null)
  const lastRunIdRef = useRef(null)
  const syncedFromBackendRef = useRef(false)
  const activeRunIdsRef = useRef(new Set())
  const alertedRunIdsRef = useRef(new Set())

  const recomputeElapsed = () => {
    if (startedAtRef.current == null) return
    setLocalElapsed(Math.max(0, Math.floor((Date.now() - startedAtRef.current) / 1000)))
  }

  useEffect(() => {
    const isActive = ACTIVE_STATES.has(status)
    if (runId && runId !== lastRunIdRef.current && isActive) {
      lastRunIdRef.current = runId
      startedAtRef.current = Date.now()
      syncedFromBackendRef.current = false
      queueMicrotask(() => setLocalElapsed(0))
    }
    if (isActive) {
      if (startedAtRef.current == null) startedAtRef.current = Date.now()
      if (timerRef.current) clearInterval(timerRef.current)
      timerRef.current = setInterval(recomputeElapsed, 1000)
      const onVisible = () => { if (document.visibilityState === 'visible') recomputeElapsed() }
      document.addEventListener('visibilitychange', onVisible)
      return () => {
        document.removeEventListener('visibilitychange', onVisible)
        if (timerRef.current) { clearInterval(timerRef.current); timerRef.current = null }
      }
    } else {
      if (timerRef.current) { clearInterval(timerRef.current); timerRef.current = null }
    }
    return () => { if (timerRef.current) clearInterval(timerRef.current) }
  }, [status, runId])

  // Sincronizar el ancla con el backend la primera vez que llega elapsed_seconds > 0.
  // Esto cubre el caso de refresh: aunque el cliente perdió el startedAt original,
  // el backend conoce el elapsed real y podemos re-anclar correctamente.
  useEffect(() => {
    const be = progress?.elapsed_seconds
    if (!syncedFromBackendRef.current && typeof be === 'number' && be > 0 && ACTIVE_STATES.has(status)) {
      startedAtRef.current = Date.now() - be * 1000
      syncedFromBackendRef.current = true
      recomputeElapsed()
    }
  }, [progress?.elapsed_seconds, status])

  useEffect(() => {
    if (!runId) return

    if (ACTIVE_STATES.has(status)) {
      activeRunIdsRef.current.add(runId)
      return
    }

    if (!ALERT_STATES.has(status)) return
    if (!activeRunIdsRef.current.has(runId)) return
    if (alertedRunIdsRef.current.has(runId)) return

    alertedRunIdsRef.current.add(runId)
    if (notificationSoundEnabled) playGeneratorDoneSound()
  }, [status, runId, notificationSoundEnabled])

  const backendElapsed = progress?.elapsed_seconds || 0
  const elapsed = !ACTIVE_STATES.has(status) && status !== 'paused'
    ? Math.round(terminalElapsedSeconds ?? progress?.elapsed_seconds ?? 0)
    : Math.round(backendElapsed > localElapsed ? backendElapsed : localElapsed)

  // No mostrar nada si está idle y sin datos
  if (status === 'idle' && !progress) return null

  // Determinar título según tipo de run
  const TITLES = {
    manual: 'BACKTEST MANUAL',
    auto:   'GENERADOR AUTO',
    llm:    'GENERADOR LLM',
    milestone: 'GENERADOR LLM · MILESTONE',
  }
  const title = TITLES[runType] || 'GENERADOR'

  // Mostrar siempre que haya un run activo o reciente (no idle)
  const showPanel = status !== 'idle' || !!progress

  if (!showPanel) return null

  if (runType === 'auto') return <AutoLiveView status={status} progress={progress} elapsed={elapsed} runId={runId}>{children}</AutoLiveView>

  return (
    <RunPanel title={title} status={status} runId={runId} runType={runType} elapsed={elapsed}>
      {runType === 'manual' && (
        <ManualPanel status={status} progress={progress} elapsed={elapsed} />
      )}
      {runType === 'auto' && (
        <AutoPanel status={status} progress={progress} elapsed={elapsed} />
      )}
      {runType === 'llm' && (
        <LLMPanel status={status} progress={progress} elapsed={elapsed} />
      )}
      {children}
      {/* Fallback si runType es null pero hay progreso */}
      {!runType && progress && (
        <AutoPanel status={status} progress={progress} elapsed={elapsed} />
      )}
    </RunPanel>
  )
}
