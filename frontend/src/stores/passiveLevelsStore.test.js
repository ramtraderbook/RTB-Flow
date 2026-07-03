import { describe, it, expect, beforeEach } from 'vitest'
import usePassiveLevelsStore from './passiveLevelsStore'

beforeEach(() => {
  usePassiveLevelsStore.setState({
    bids: [],
    asks: [],
    currentPrice: 0,
    preset: 'MEDIUM',
    lastUpdateTs: 0,
    stale: false,
  })
})

describe('passiveLevelsStore — applyPassiveLevelsUpdate', () => {
  it('is a no-op for null/undefined payload', () => {
    const before = usePassiveLevelsStore.getState()
    usePassiveLevelsStore.getState().applyPassiveLevelsUpdate(null)
    expect(usePassiveLevelsStore.getState()).toBe(before)
    usePassiveLevelsStore.getState().applyPassiveLevelsUpdate(undefined)
    expect(usePassiveLevelsStore.getState()).toBe(before)
  })

  it('applies bids/asks/currentPrice/ts when preset matches the store preset', () => {
    usePassiveLevelsStore.getState().applyPassiveLevelsUpdate({
      ts: 123,
      current_price: 95000,
      preset: 'MEDIUM',
      bids: [{ price: 94000 }],
      asks: [{ price: 96000 }],
    })
    const s = usePassiveLevelsStore.getState()
    expect(s.bids).toEqual([{ price: 94000 }])
    expect(s.asks).toEqual([{ price: 96000 }])
    expect(s.currentPrice).toBe(95000)
    expect(s.lastUpdateTs).toBe(123)
    expect(s.stale).toBe(false)
  })

  it('applies data when payload.preset is absent, preserving the current preset', () => {
    usePassiveLevelsStore.getState().applyPassiveLevelsUpdate({
      ts: 1,
      current_price: 100,
      bids: [{ price: 99 }],
      asks: [],
    })
    const s = usePassiveLevelsStore.getState()
    expect(s.preset).toBe('MEDIUM')
    expect(s.currentPrice).toBe(100)
  })

  it('discards the payload when payload.preset does not match the store preset', () => {
    const before = usePassiveLevelsStore.getState()
    usePassiveLevelsStore.getState().applyPassiveLevelsUpdate({
      ts: 999,
      current_price: 1,
      preset: 'WIDE', // store preset is MEDIUM
      bids: [{ price: 1 }],
      asks: [],
    })
    expect(usePassiveLevelsStore.getState()).toBe(before)
  })

  it('defaults bids/asks to empty arrays and currentPrice to 0 when omitted', () => {
    usePassiveLevelsStore.getState().applyPassiveLevelsUpdate({ preset: 'MEDIUM' })
    const s = usePassiveLevelsStore.getState()
    expect(s.bids).toEqual([])
    expect(s.asks).toEqual([])
    expect(s.currentPrice).toBe(0)
  })
})

describe('passiveLevelsStore — setPreset / markStale', () => {
  it('setPreset updates the preset', () => {
    usePassiveLevelsStore.getState().setPreset('WIDE')
    expect(usePassiveLevelsStore.getState().preset).toBe('WIDE')
  })

  it('markStale toggles the stale flag', () => {
    usePassiveLevelsStore.getState().markStale(true)
    expect(usePassiveLevelsStore.getState().stale).toBe(true)
    usePassiveLevelsStore.getState().markStale(false)
    expect(usePassiveLevelsStore.getState().stale).toBe(false)
  })
})
