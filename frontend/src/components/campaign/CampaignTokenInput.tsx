export default function CampaignTokenInput({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  return <label>Token de operador <input type="password" autoComplete="off" value={value} onChange={event => onChange(event.target.value)} /></label>
}
