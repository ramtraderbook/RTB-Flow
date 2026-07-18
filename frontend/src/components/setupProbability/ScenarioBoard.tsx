/**
 * ScenarioBoard — GET /live/scenarios rendered as cards (P̂/N/CI/status +
 * confirmation meter), with a live-context strip on top (opening type,
 * prior VAH/VAL/VPOC, volume_z/delta_z buckets) from GET /live/context.
 *
 * Honesty (spec.md "Live Scenario Classification and Freshness", "Scenario
 * Board and Study Explorer UI"):
 *   - a stale/WS-reconnecting snapshot degrades to an explicit stale badge,
 *     never a guessed classification (`context.degraded`, backend-computed).
 *   - `status: 'INSUFFICIENT_DATA'` cards render `InsufficientDataBadge`,
 *     never a fabricated P̂.
 *   - the confirmation meter renders the backend's `confirmation` field
 *     verbatim (`confirmed` | `confirmation-pending`) — it is never
 *     recomputed client-side.
 *
 * ONH/ONL/IB/gap badges are NOT rendered here: the live `LiveContext`
 * payload (Batch 3) only carries Study B's opening-context fields
 * (opening_context, prior VAH/VAL/VPOC, volume_z/delta_z buckets) — Studies
 * A/C/D (overnight/IB/gap) land in Batch 5. Showing those badges today
 * would mean fabricating data that doesn't exist on the wire yet, which the
 * project's honesty contract forbids; an explicit note says so instead.
 */
import { formatNumber } from '../../utils/format'
import InsufficientDataBadge, { StatusPill } from './InsufficientDataBadge'
import { useLiveScenarios, type LiveScenarioEntry } from '../../hooks/useSetupProbability'
import {
  TEXT_MUTED,
  TEXT_SECONDARY,
  TEXT_PRIMARY,
  BORDER,
  MONO,
  POSITIVE,
  WARNING,
  NEUTRAL,
} from './setupProbabilityTheme'

const styles = {
  wrap: { display: 'flex', flexDirection: 'column' as const, gap: 10 },
  contextStrip: {
    display: 'flex',
    flexWrap: 'wrap' as const,
    alignItems: 'center' as const,
    gap: 10,
    padding: '8px 10px',
    border: `1px solid ${BORDER}`,
    borderRadius: 6,
    fontSize: 10,
  },
  contextItem: { color: TEXT_SECONDARY },
  contextLabel: { color: TEXT_MUTED },
  contextValue: { color: TEXT_PRIMARY, fontFamily: MONO },
  badge: (color: string) => ({
    display: 'inline-flex',
    alignItems: 'center' as const,
    gap: 4,
    padding: '2px 8px',
    borderRadius: 4,
    fontWeight: 'bold' as const,
    color: 'white',
    background: color,
    fontSize: 9,
    letterSpacing: '0.04em',
  }),
  staleNote: { color: TEXT_MUTED, fontSize: 9, fontStyle: 'italic' as const },
  scopeNote: { color: TEXT_MUTED, fontSize: 9, fontStyle: 'italic' as const, marginTop: -2 },
  grid: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(260px, 1fr))', gap: 10 },
  card: (dim: boolean) => ({
    border: `1px solid ${BORDER}`,
    borderRadius: 8,
    padding: 12,
    opacity: dim ? 0.65 : 1,
  }),
  cardHeader: { display: 'flex', justifyContent: 'space-between' as const, alignItems: 'flex-start' as const, gap: 8 },
  setupText: { color: TEXT_PRIMARY, fontSize: 11, fontWeight: 'bold' as const, lineHeight: 1.4 },
  pHat: { fontSize: 24, fontWeight: 'bold' as const, color: TEXT_PRIMARY, fontFamily: MONO, marginTop: 6 },
  meta: { color: TEXT_MUTED, fontSize: 10, marginTop: 2 },
  ciLine: { color: TEXT_SECONDARY, fontSize: 10, marginTop: 4, fontFamily: MONO },
  confirmMeter: { display: 'flex', alignItems: 'center' as const, gap: 6, marginTop: 8, fontSize: 10 },
  dot: (color: string) => ({ width: 8, height: 8, borderRadius: '50%', background: color, display: 'inline-block' }),
  empty: { color: TEXT_MUTED, fontSize: 11, padding: 12 },
  loading: { color: TEXT_MUTED, fontSize: 11, padding: 12 },
}

function formatProbability(p: number | null | undefined): string {
  if (p == null || Number.isNaN(p)) return '—'
  return formatNumber(p * 100, 1) + '%'
}

function formatBucket(b: string | null | undefined): string {
  return b || '—'
}

function setupTextFor(entry: LiveScenarioEntry): string {
  const opening = entry.filters?.opening_context
  const bucket = entry.filters?.volume_z_bucket
  const base = opening ? String(opening).replace(/_/g, ' ') : entry.cell_key
  return bucket ? `${base} · volumen ${bucket}` : base
}

function ConfirmationMeter({ confirmation }: { confirmation?: string | null }) {
  const confirmed = confirmation === 'confirmed'
  const color = confirmed ? POSITIVE : NEUTRAL
  const label = confirmed ? 'confirmado (filtro de volumen/delta en línea)' : 'pendiente de confirmación'
  return (
    <div style={styles.confirmMeter}>
      <span style={styles.dot(color)} aria-hidden="true" />
      <span style={{ color: TEXT_SECONDARY }}>{label}</span>
    </div>
  )
}

function ScenarioCard({ entry }: { entry: LiveScenarioEntry }) {
  const insufficient = entry.status === 'INSUFFICIENT_DATA'
  return (
    <div className="bg-panel" style={styles.card(insufficient)} data-testid={`scenario-card-${entry.cell_key}`}>
      <div style={styles.cardHeader}>
        <span style={styles.setupText}>{setupTextFor(entry)}</span>
        <StatusPill status={entry.status} />
      </div>

      {insufficient ? (
        <div style={{ marginTop: 8 }}>
          <InsufficientDataBadge n={entry.n} />
        </div>
      ) : (
        <>
          <div style={styles.pHat}>{formatProbability(entry.p_hat)}</div>
          <div style={styles.meta}>N = {formatNumber(entry.n, 0)}</div>
          <div style={styles.ciLine}>
            CI [{formatProbability(entry.ci_low)} – {formatProbability(entry.ci_high)}]
            {entry.ci_method && <span style={{ color: TEXT_MUTED }}> ({entry.ci_method})</span>}
          </div>
        </>
      )}

      <ConfirmationMeter confirmation={entry.confirmation} />

      <div style={styles.meta}>
        {entry.study_id} · {entry.study_version} · {entry.data_range}
      </div>
    </div>
  )
}

export default function ScenarioBoard() {
  const { context, scenarios, loading, isStale, error } = useLiveScenarios()

  return (
    <div style={styles.wrap}>
      <div style={styles.contextStrip} data-testid="live-context-strip">
        {context?.degraded ? (
          <>
            <span style={styles.badge(WARNING)} data-testid="live-context-stale-badge">
              STALE
            </span>
            <span style={styles.contextItem}>{context.degraded_reason || 'contexto no disponible'}</span>
          </>
        ) : context ? (
          <>
            <span style={styles.badge(POSITIVE)}>LIVE</span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>apertura: </span>
              <span style={styles.contextValue}>{context.opening_context || '—'}</span>
            </span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>VAH prior: </span>
              <span style={styles.contextValue}>{formatNumber(context.prior_vah)}</span>
            </span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>VAL prior: </span>
              <span style={styles.contextValue}>{formatNumber(context.prior_val)}</span>
            </span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>VPOC prior: </span>
              <span style={styles.contextValue}>{formatNumber(context.prior_vpoc)}</span>
            </span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>volume_z: </span>
              <span style={styles.contextValue}>{formatBucket(context.volume_z_bucket)}</span>
            </span>
            <span style={styles.contextItem}>
              <span style={styles.contextLabel}>delta_z: </span>
              <span style={styles.contextValue}>{formatBucket(context.delta_z_bucket)}</span>
            </span>
          </>
        ) : (
          <span style={styles.contextItem}>{loading ? 'Cargando contexto…' : 'Sin contexto disponible'}</span>
        )}
      </div>
      <div style={styles.scopeNote}>
        ONH/ONL, IB y gap se incorporan con los Estudios A/C/D (pendientes) — no se muestran acá para
        no fabricar datos que el backend todavía no publica.
      </div>

      {error && !context && (
        <div style={{ color: '#fca5a5', fontSize: 11 }} role="alert">
          {error}
        </div>
      )}

      {loading && scenarios.length === 0 ? (
        <div style={styles.loading}>Cargando escenarios…</div>
      ) : scenarios.length === 0 ? (
        <div style={styles.empty} data-testid="scenario-board-empty">
          {context?.degraded
            ? 'Sin escenarios: el contexto en vivo está degradado (ver arriba).'
            : 'Sin escenarios activos para el contexto actual — puede que aún no haya Probability Books construidos, o que ninguna celda coincida con la apertura de hoy.'}
        </div>
      ) : (
        <div style={styles.grid}>
          {scenarios.map((s) => (
            <ScenarioCard key={`${s.study_id}:${s.cell_key}`} entry={s} />
          ))}
        </div>
      )}
    </div>
  )
}
