/**
 * CampaignList — lists all known campaigns (`GET /api/campaigns`), lets the
 * operator select one. Read-only: no create/edit/delete affordance (a new
 * campaign is authored server-side via `campaign.authoring`, out of scope
 * for this read-only UI slice).
 */
import type { Campaign } from './campaignApi'
import ApiErrorBanner from './ApiErrorBanner'
import { formatTimestamp } from '../../utils/formatNumber'
import { BORDER, ROW_ALT, TEXT_PRIMARY, TEXT_SECONDARY, TEXT_MUTED, ACCENT } from './campaignTheme'
import type { UseCampaignsListResult } from './useCampaignData'

const styles = {
  card: { border: `1px solid ${BORDER}`, borderRadius: 8, padding: 12 },
  title: {
    color: TEXT_SECONDARY,
    fontSize: 11,
    fontWeight: 'bold' as const,
    letterSpacing: '0.04em',
    textTransform: 'uppercase' as const,
    marginBottom: 8,
  },
  // `background` is resolved here from BOTH the active-selection flag and
  // the zebra-stripe flag (active wins) — a plain object-spread merge of
  // `row(active)` then a separate `{ background: ROW_ALT }` would silently
  // overwrite the selection fill on odd rows, since `row()` always sets an
  // explicit `background` (never omits the key). See Judgment Day finding
  // I.
  row: (active: boolean, striped: boolean) => ({
    display: 'flex',
    flexDirection: 'column' as const,
    gap: 2,
    padding: '6px 8px',
    borderRadius: 4,
    cursor: 'pointer',
    background: active ? `${ACCENT}22` : striped ? ROW_ALT : 'transparent',
    border: `1px solid ${active ? ACCENT : 'transparent'}`,
  }),
  id: { color: TEXT_PRIMARY, fontSize: 11, fontFamily: "'JetBrains Mono', monospace" },
  meta: { color: TEXT_MUTED, fontSize: 9 },
  empty: { color: TEXT_MUTED, fontSize: 11, padding: 8 },
}

export default function CampaignList({
  state,
  selectedCampaignId,
  onSelect,
}: {
  state: UseCampaignsListResult
  selectedCampaignId: string | null
  onSelect: (campaignId: string) => void
}) {
  const { data, loading, error } = state

  return (
    <div className="bg-panel" style={styles.card}>
      <div style={styles.title}>Campañas</div>

      {loading && <div style={styles.empty}>Cargando campañas…</div>}
      {!loading && error && <ApiErrorBanner error={error} />}
      {!loading && !error && (!data || data.length === 0) && (
        <div style={styles.empty}>No hay campañas registradas.</div>
      )}
      {!loading && !error && data && data.length > 0 && (
        <div role="listbox" aria-label="Campañas" style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
          {data.map((campaign: Campaign, i) => (
            <div
              key={campaign.campaign_id}
              role="option"
              tabIndex={0}
              onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(campaign.campaign_id) } }}
              aria-selected={campaign.campaign_id === selectedCampaignId}
              style={styles.row(campaign.campaign_id === selectedCampaignId, i % 2 === 1)}
              onClick={() => onSelect(campaign.campaign_id)}
            >
              <span style={styles.id}>{campaign.campaign_id}</span>
              <span style={styles.meta}>
                {campaign.symbol} · IS {campaign.is_from} → {campaign.is_to} · {campaign.status}
              </span>
              <span style={styles.meta}>{formatTimestamp(campaign.created_at_ms)}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
