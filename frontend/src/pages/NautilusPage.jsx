import NautilusPanel from '../components/nautilus/NautilusPanel'

export default function NautilusPage() {
  return (
    <div
      style={{
        height: '100%',
        overflowY: 'auto',
        padding: '8px',
        display: 'flex',
        flexDirection: 'column',
        gap: '8px',
      }}
    >
      <NautilusPanel />
    </div>
  )
}
