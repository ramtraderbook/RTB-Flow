import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import useWebSocket from '../hooks/useWebSocket'
import useStore from '../hooks/useStore'
import useUiStore from '../stores/uiStore'
import Header from '../components/Header'
import TradingPage from '../pages/TradingPage'

class FakeSocket {
  static CONNECTING = 0; static OPEN = 1; static CLOSING = 2; static CLOSED = 3
  static current: FakeSocket
  readyState = FakeSocket.OPEN
  onopen: any; onmessage: any; onclose: any; onerror: any
  constructor() { FakeSocket.current = this }
  send() {} close() {} addEventListener() {}
  message(type: string, data: any) { this.onmessage({ data: JSON.stringify({ type, data }) }) }
}
function SocketHook() { useWebSocket(); return null }
const source = (fresh: boolean, mode = 'node') => ({ mode, fresh, seq: 3, age_ms: 4200 })
beforeEach(() => {
  vi.stubGlobal('WebSocket', FakeSocket)
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: async () => ({}) }))
  localStorage.clear()
  useStore.setState({ indicatorSource: null } as any)
  useUiStore.setState({ workspaceMode: 'fixed', colVisible: { 1: true, 2: true, 3: true, 4: true, 5: true } })
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

describe('indicadores del nodo', () => {
  it('stores snapshot and update metadata separately from modules, and clears absent snapshot metadata', async () => {
    vi.useFakeTimers()
    render(<SocketHook />)
    act(() => FakeSocket.current.message('snapshot', { indicators: { general: { x: 1 }, orderflow: {}, depth: { wall: 2 }, indicator_source: source(true) } }))
    expect((useStore.getState() as any).indicatorSource).toEqual(source(true))
    expect(useStore.getState().indicators).not.toHaveProperty('indicator_source')
    act(() => { FakeSocket.current.message('indicator_update', { general: { x: null }, orderflow: {}, depth: { wall: 2 }, indicator_source: source(false) }); vi.advanceTimersByTime(150) })
    expect((useStore.getState() as any).indicatorSource).toEqual(source(false))
    expect(useStore.getState().indicators.general.x).toBeNull()
    expect(useStore.getState().indicators.depth.wall).toBe(2)
    expect(useStore.getState().indicators).not.toHaveProperty('indicator_source')
    act(() => { FakeSocket.current.message('indicator_update', { general: { x: 2 } }); vi.advanceTimersByTime(150) })
    expect((useStore.getState() as any).indicatorSource).toBeNull()
    expect(useStore.getState().indicators.general.x).toBe(2)
    act(() => FakeSocket.current.message('snapshot', { indicator_source: source(false), indicators: { general: { x: null }, orderflow: {}, depth: {} } }))
    expect((useStore.getState() as any).indicatorSource).toEqual(source(false))
    act(() => FakeSocket.current.message('snapshot', { indicators: { general: { x: 3 }, orderflow: {}, depth: {} } }))
    expect((useStore.getState() as any).indicatorSource).toBeNull()
    vi.useRealTimers()
  })
  it('shows only node badge with freshness and age', () => {
    useStore.setState({ indicatorSource: source(true) } as any)
    render(<MemoryRouter><Header /></MemoryRouter>)
    expect(screen.getByText('Indicadores: Motor Rust')).toBeInTheDocument()
    act(() => useStore.setState({ indicatorSource: source(false) } as any))
    expect(screen.getByText(/Indicadores sin actualizar.*4s/)).toBeInTheDocument()
    act(() => useStore.setState({ indicatorSource: source(false, 'legacy') } as any))
    expect(screen.queryByText(/Indicadores sin actualizar/)).not.toBeInTheDocument()
  })
  it.each(['fixed', 'dockable'] as const)('dims indicators but not depth in %s layout only for stale node', (mode) => {
    localStorage.setItem('rtb.column5.visibleTables.v2', JSON.stringify({ levels: true, 'depth-alerts': true }))
    useUiStore.setState({ workspaceMode: mode })
    useStore.setState({ connected: true, indicatorSource: source(false) } as any)
    render(<MemoryRouter><TradingPage /></MemoryRouter>)
    expect(document.getElementById('panel-levels')).toHaveStyle({ opacity: '0.55' })
    expect(document.getElementById('panel-depth-alerts')).not.toHaveStyle({ opacity: '0.55' })
    expect(document.getElementById('panel-dom')).not.toHaveStyle({ opacity: '0.55' })
    expect(document.getElementById('panel-volume')).toHaveStyle({ opacity: '0.55' })
    expect(document.getElementById('panel-trades')).toHaveStyle({ opacity: '0.55' })
    expect(screen.getByText('OrderBook').parentElement?.parentElement?.parentElement).not.toHaveStyle({ opacity: '0.55' })
    expect(within(document.getElementById('panel-footprint-live')!).getByText('Vol').parentElement).toHaveStyle({ opacity: '0.55' })
    act(() => useStore.setState({ indicatorSource: source(true) } as any))
    expect(document.getElementById('panel-levels')).not.toHaveStyle({ opacity: '0.55' })
    act(() => useStore.setState({ indicatorSource: source(false, 'shadow') } as any))
    expect(document.getElementById('panel-levels')).not.toHaveStyle({ opacity: '0.55' })
  })
})
