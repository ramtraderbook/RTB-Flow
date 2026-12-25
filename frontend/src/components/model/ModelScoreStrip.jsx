import { formatNumber } from '../../utils/format'
import {
  formatExposure,
  formatUtcHhMm,
  isNum,
  scoreLabelColor,
  scoreReason,
  topContributions,
} from './modelFormat'

const MUTED = 'var(--color-text-muted)'
const TEXT_DIM = 'var(--color-text-secondary)'

export default function ModelScoreStrip({ score }) {
  const status = score && typeof score === 'object' ? score.status : 'error'
  const info = (
    <span
      data-testid="model-score-info"
      style={{ marginLeft: 'auto', color: MUTED, fontSize: 9, whiteSpace: 'nowrap', flexShrink: 0 }}
    >
      Informativo · no opera
    </span>
  )

  if (!score || status !== 'ok') {
    return (
      <div
        data-testid="model-score-strip"
        className="px-3 py-2 border-b border-border flex-shrink-0"
        style={{
          display: 'flex',
          flexWrap: 'wrap',
          alignItems: 'center',
          gap: '4px 10px',
          minWidth: 0,
          maxWidth: '100%',
          boxSizing: 'border-box',
          color: MUTED,
          fontSize: 10,
          lineHeight: 1.35,
        }}
      >
        <span style={{ color: MUTED }}>Modelo</span>
        <span data-testid="model-score-unavailable" style={{ color: MUTED, fontWeight: 600 }}>
          Sin puntaje
        </span>
        <span data-testid="model-score-reason" style={{ color: MUTED, minWidth: 0, overflowWrap: 'anywhere' }}>
          {scoreReason(status, score)}
        </span>
        {info}
      </div>
    )
  }

  const scorePct = isNum(score.score_percentile)
    ? Math.max(0, Math.min(100, score.score_percentile))
    : null
  const color = scoreLabelColor(score.label)
  const exposureText = formatExposure(score.target_exposure)
  const nextDecision = formatUtcHhMm(score.next_decision_ts)
  const pushes = topContributions(score.contributions_ridge)
  const labelText = typeof score.label === 'string' && score.label ? score.label : 'sin etiqueta'

  return (
    <div
      data-testid="model-score-strip"
      className="px-3 py-2 border-b border-border flex-shrink-0"
      style={{
        display: 'flex',
        flexWrap: 'wrap',
        alignItems: 'center',
        gap: '6px 12px',
        minWidth: 0,
        maxWidth: '100%',
        boxSizing: 'border-box',
        color: TEXT_DIM,
        fontSize: 10,
        lineHeight: 1.35,
      }}
    >
      <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8, flex: '1 1 220px', minWidth: 0, maxWidth: '100%' }}>
        <span style={{ color: TEXT_DIM, whiteSpace: 'nowrap' }}>Modelo</span>
        <span
          data-testid="model-score-gauge"
          title={`Puntaje ${scorePct === null ? '—' : formatNumber(scorePct, 2)} de 100`}
          style={{
            position: 'relative',
            flex: '1 1 120px',
            minWidth: 100,
            maxWidth: 260,
            height: 6,
            backgroundColor: 'var(--color-border)',
            borderRadius: 3,
          }}
        >
          <span
            data-testid="model-score-fill"
            style={{
              position: 'absolute',
              left: 0,
              top: 0,
              bottom: 0,
              width: `${scorePct ?? 0}%`,
              backgroundColor: color,
              borderRadius: 3,
              display: 'block',
            }}
          />
          {[10, 50, 90].map((mark) => (
            <span
              key={mark}
              data-testid={`model-score-mark-${mark}`}
              title={`${mark}`}
              style={{
                position: 'absolute',
                left: `${mark}%`,
                top: -2,
                bottom: -2,
                width: 1,
                backgroundColor: TEXT_DIM,
                opacity: 0.75,
                display: 'block',
              }}
            />
          ))}
        </span>
        <span
          data-testid="model-score-value"
          className="font-mono"
          style={{ color, fontWeight: 700, fontSize: 11, minWidth: 34, textAlign: 'right', whiteSpace: 'nowrap' }}
        >
          {scorePct === null ? '—' : formatNumber(scorePct, 1)}
        </span>
        <span data-testid="model-score-label" style={{ color, fontSize: 10, fontWeight: 600, whiteSpace: 'nowrap' }}>
          {labelText}
        </span>
      </span>

      <span data-testid="model-score-position" style={{ color: TEXT_DIM, whiteSpace: 'nowrap' }}>
        <span style={{ color: MUTED }}>Postura: </span>
        {exposureText || '—'}
      </span>

      {nextDecision && (
        <span data-testid="model-score-next-decision" style={{ color: MUTED, whiteSpace: 'nowrap' }}>
          próxima decisión {nextDecision} UTC
        </span>
      )}

      <span data-testid="model-score-pushes" style={{ color: TEXT_DIM, whiteSpace: 'nowrap' }}>
        <span style={{ color: MUTED }}>Qué empuja: </span>
        {pushes}
      </span>

      {info}
    </div>
  )
}
