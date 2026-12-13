/**
 * LiveApiTokenInput — operator-supplied token field for RTB_LIVE_API_TOKEN
 * -gated mutating live endpoints (/start /stop /flatten).
 *
 * Presentational only: the actual persistence lives in useLiveApiToken
 * (localStorage key `rtb_live_api_token`), owned by the caller
 * (NautilusLivePanel) so the same token value can be threaded into
 * ControlBar and FlattenAllButton. Value is masked (type="password") and
 * never logged.
 *
 * Props:
 *   token: string — current token value (empty string = no auth header sent)
 *   onChange: (next: string) => void
 */
const CARD = { background: 'var(--color-panel-alt)', borderRadius: 6, padding: '8px 14px' }

interface LiveApiTokenInputProps {
  token: string
  onChange: (next: string) => void
}

export default function LiveApiTokenInput({ token, onChange }: LiveApiTokenInputProps) {
  return (
    <div style={{ ...CARD, display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8, flexWrap: 'wrap' }}>
      <label
        htmlFor="rtb-live-api-token"
        style={{ color: 'var(--color-text-muted)', fontFamily: 'monospace', fontSize: 11, letterSpacing: '0.06em' }}
      >
        LIVE API TOKEN
      </label>
      <input
        id="rtb-live-api-token"
        type="password"
        autoComplete="off"
        value={token}
        onChange={(e) => onChange(e.target.value)}
        placeholder="optional — only if RTB_LIVE_API_TOKEN is configured server-side"
        style={{
          flex: '1 1 260px',
          maxWidth: 360,
          background: 'var(--color-bg)',
          border: '1px solid var(--color-border-strong)',
          borderRadius: 4,
          fontFamily: 'monospace',
          fontSize: 12,
          padding: '5px 8px',
          color: 'var(--color-fg)',
          outline: 'none',
        }}
      />
      <span style={{ color: 'var(--color-text-muted)', fontFamily: 'monospace', fontSize: 10 }}>
        stored only in this browser — sent as X-RTB-Live-Token on Start/Stop/Flatten
      </span>
    </div>
  )
}
