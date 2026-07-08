import CachePanel from '../components/generator/CachePanel'

// ── Page ──────────────────────────────────────────────────────────────────────
// Hosts the Indicator Cache panel on its own route (/indicator-cache), split out
// of /generator so the Generator stays focused on strategy discovery (AUTO + LLM).
// CachePanel is a left-column panel, so we cap its width instead of stretching it.

export default function IndicatorCachePage() {
  return (
    <div
      style={{
        height: '100%',
        overflowY: 'auto',
        padding: '8px',
      }}
    >
      <div style={{ maxWidth: 640 }}>
        <CachePanel />
      </div>
    </div>
  )
}
