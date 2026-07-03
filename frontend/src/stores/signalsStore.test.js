import { describe, it, expect, beforeEach } from 'vitest'
import useSignalsStore from './signalsStore'

beforeEach(() => {
  useSignalsStore.setState({
    signals: [],
    filters: { CRITICAL: true, IMPORTANT: true, INFO: true },
  })
})

describe('signalsStore — push / clear', () => {
  it('push appends a signal', () => {
    useSignalsStore.getState().push({ level: 'INFO', msg: 'a' })
    expect(useSignalsStore.getState().signals).toHaveLength(1)
  })

  it('clear empties the signals buffer', () => {
    useSignalsStore.getState().push({ level: 'INFO', msg: 'a' })
    useSignalsStore.getState().clear()
    expect(useSignalsStore.getState().signals).toHaveLength(0)
  })

  it('caps the buffer at MAX_SIGNALS (500), dropping the oldest', () => {
    for (let i = 0; i < 510; i++) {
      useSignalsStore.getState().push({ level: 'INFO', idx: i })
    }
    const signals = useSignalsStore.getState().signals
    expect(signals).toHaveLength(500)
    // Oldest 10 dropped; buffer keeps idx 10..509.
    expect(signals[0].idx).toBe(10)
    expect(signals[signals.length - 1].idx).toBe(509)
  })
})

describe('signalsStore — toggleLevel', () => {
  it('flips the filter for a known level', () => {
    useSignalsStore.getState().toggleLevel('CRITICAL')
    expect(useSignalsStore.getState().filters.CRITICAL).toBe(false)
    useSignalsStore.getState().toggleLevel('CRITICAL')
    expect(useSignalsStore.getState().filters.CRITICAL).toBe(true)
  })

  it('is a no-op for an unknown level', () => {
    const before = useSignalsStore.getState().filters
    useSignalsStore.getState().toggleLevel('NOT_A_LEVEL')
    expect(useSignalsStore.getState().filters).toBe(before)
  })
})

describe('signalsStore — getFiltered', () => {
  it('returns only signals whose level is enabled in filters', () => {
    useSignalsStore.getState().push({ level: 'CRITICAL', id: 1 })
    useSignalsStore.getState().push({ level: 'INFO', id: 2 })
    useSignalsStore.getState().toggleLevel('INFO') // disable INFO
    const filtered = useSignalsStore.getState().getFiltered()
    expect(filtered).toHaveLength(1)
    expect(filtered[0].id).toBe(1)
  })
})

describe('signalsStore — getCounts', () => {
  it('tallies signals per level plus a total', () => {
    useSignalsStore.getState().push({ level: 'CRITICAL' })
    useSignalsStore.getState().push({ level: 'CRITICAL' })
    useSignalsStore.getState().push({ level: 'INFO' })
    const counts = useSignalsStore.getState().getCounts()
    expect(counts).toEqual({ CRITICAL: 2, IMPORTANT: 0, INFO: 1, total: 3 })
  })
})
