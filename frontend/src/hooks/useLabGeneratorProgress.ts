import { useEffect } from 'react'
import { getAppProfile } from '../config/appProfile'
import useStore from './useStore'

// The dedicated socket uses Vite's same-origin Lab proxy, never the Data feed.
export default function useLabGeneratorProgress() {
  useEffect(() => {
    if (getAppProfile() !== 'lab') return
    let stopped = false
    let socket: WebSocket | null = null
    let timer: ReturnType<typeof setTimeout> | undefined
    let delay = 1000
    const reconnect = () => {
      if (stopped || timer) return
      timer = setTimeout(() => { timer = undefined; connect() }, delay)
      delay = Math.min(delay * 2, 30000)
    }
    const connect = () => {
      if (stopped) return
      try {
        const protocol = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
        const ws = new WebSocket(`${protocol}//${window.location.host}/ws/lab/generator`)
        socket = ws
        ws.onopen = () => { delay = 1000 }
        ws.onmessage = (event) => {
          try {
            const message = JSON.parse(event.data)
            if (message?.type === 'generator_progress' && message.data !== undefined) {
              useStore.getState().updateGeneratorProgress(message.data)
            }
          } catch { /* Ignore malformed messages. */ }
        }
        ws.onclose = () => { if (socket === ws) { socket = null; reconnect() } }
        ws.onerror = () => { ws.close() }
      } catch { reconnect() }
    }
    connect()
    return () => {
      stopped = true
      if (timer) clearTimeout(timer)
      if (socket) {
        socket.onopen = null
        socket.onmessage = null
        socket.onclose = null
        socket.onerror = null
        socket.close()
      }
    }
  }, [])
}
