import { useState, useEffect, useRef } from 'react'
import useStore from '../hooks/useStore'

export default function Footer() {
  const [utcTime, setUtcTime] = useState('')
  const [tradesPerSec, setTradesPerSec] = useState(0)
  const msgCountRef = useRef(0)

  // Reloj UTC
  useEffect(() => {
    const tick = () => {
      const now = new Date()
      const hh = String(now.getUTCHours()).padStart(2, '0')
      const mm = String(now.getUTCMinutes()).padStart(2, '0')
      const ss = String(now.getUTCSeconds()).padStart(2, '0')
      setUtcTime(`${hh}:${mm}:${ss}`)
    }
    tick()
    const id = setInterval(tick, 1000)
    return () => clearInterval(id)
  }, [])

  // Imperative subscription: increments counter exactly once per inbound WS
  // message (wsMsgCount is bumped only inside touchConnection, which fires
  // once per message before the type switch). Avoids double-count caused by
  // touchConnection + touchHeartbeat/touchMarketData both writing lastUpdate.
  // Footer still re-renders only ~1/s via the setInterval below.
  useEffect(() => {
    const unsubscribe = useStore.subscribe((state, prevState) => {
      if (state.wsMsgCount !== prevState.wsMsgCount) {
        msgCountRef.current += 1
      }
    })
    return unsubscribe
  }, [])

  useEffect(() => {
    const id = setInterval(() => {
      setTradesPerSec(msgCountRef.current)
      msgCountRef.current = 0
    }, 1000)
    return () => clearInterval(id)
  }, [])

  return (
    <footer
      className="fixed bottom-0 left-0 right-0 z-50 flex items-center justify-between px-5"
      style={{
        backgroundColor: '#0d1320',
        borderTop: '1px solid #1e293b',
        height: '32px',
      }}
    >
      <span className="font-mono text-sm" style={{ color: '#475569' }}>
        UTC {utcTime}
      </span>
      <span className="font-mono text-sm" style={{ color: '#475569' }}>
        Msgs/s: <span style={{ color: '#94a3b8' }}>{tradesPerSec}</span>
      </span>
      <span className="text-sm" style={{ color: '#334155' }}>
        RamTraderBook Flow v1.0
      </span>
    </footer>
  )
}
