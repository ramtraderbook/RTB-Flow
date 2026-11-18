import { act, cleanup, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import useLabGeneratorProgress from './useLabGeneratorProgress'
import useGeneratorProgressSync from './useGeneratorProgressSync'
import useStore from './useStore'
import { useGeneratorStore } from './useGenerator'

class Socket {
  static instances: Socket[] = []
  url: string
  onmessage: ((event: { data: string }) => void) | null = null
  onopen: (() => void) | null = null
  onclose: (() => void) | null = null
  onerror: (() => void) | null = null
  constructor(url: string) { this.url = url; Socket.instances.push(this) }
  close() {}
}
beforeEach(() => { Socket.instances = []; vi.stubGlobal('WebSocket', Socket); useStore.setState({ generatorProgress: null }); useGeneratorStore.setState({ status: 'idle', progress: null, runId: null, runType: null }) })
afterEach(() => { cleanup(); vi.useRealTimers(); vi.unstubAllGlobals(); vi.unstubAllEnvs() })

it.each(['', 'data'])('does not connect for profile %s', profile => {
  vi.stubEnv('VITE_APP_PROFILE', profile)
  renderHook(() => useLabGeneratorProgress())
  expect(Socket.instances).toHaveLength(0)
})
it('connects to same-origin Lab and delivers progress to the generator store', () => {
  vi.stubEnv('VITE_APP_PROFILE', 'lab')
  renderHook(() => { useLabGeneratorProgress(); useGeneratorProgressSync() })
  expect(Socket.instances).toHaveLength(1)
  const socket = Socket.instances[0]
  expect(socket.url).toBe(`${location.protocol === 'https:' ? 'wss:' : 'ws:'}//${location.host}/ws/lab/generator`)
  act(() => socket.onmessage?.({ data: JSON.stringify({ type: 'generator_progress', data: { run_id: 'gen_1', status: 'backtesting' } }) }))
  expect(useGeneratorStore.getState()).toMatchObject({ runId: 'gen_1', status: 'backtesting' })
})
it('reconnects with increasing delay and stops on unmount', () => {
  vi.useFakeTimers(); vi.stubEnv('VITE_APP_PROFILE', 'lab')
  const view = renderHook(() => useLabGeneratorProgress())
  act(() => Socket.instances[0].onclose?.())
  act(() => vi.advanceTimersByTime(1000))
  expect(Socket.instances).toHaveLength(2)
  act(() => Socket.instances[1].onclose?.())
  act(() => vi.advanceTimersByTime(1000))
  expect(Socket.instances).toHaveLength(2)
  act(() => vi.advanceTimersByTime(1000))
  expect(Socket.instances).toHaveLength(3)
  act(() => Socket.instances[2].onclose?.())
  view.unmount(); act(() => vi.advanceTimersByTime(10000))
  expect(Socket.instances).toHaveLength(3)
})
