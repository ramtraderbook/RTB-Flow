import { describe, it, expect, beforeEach } from 'vitest'
import useSparklineStore from './sparklineStore'

beforeEach(() => {
  useSparklineStore.setState({ buffers: {} })
})

describe('sparklineStore — sample guards', () => {
  it('sample(null) is a no-op', () => {
    useSparklineStore.getState().sample(null)
    expect(useSparklineStore.getState().buffers).toEqual({})
  })

  it('sample({}) with no `.of` is a no-op', () => {
    useSparklineStore.getState().sample({})
    expect(useSparklineStore.getState().buffers).toEqual({})
  })

  it('sample(undefined) is a no-op', () => {
    useSparklineStore.getState().sample(undefined)
    expect(useSparklineStore.getState().buffers).toEqual({})
  })
})

describe('sparklineStore — raw series push', () => {
  it('pushes a raw of[] value into its buffer', () => {
    useSparklineStore.getState().sample({ of: { cvd_5m: 10 }, oi: null })
    expect(useSparklineStore.getState().buffers.cvd_5m).toEqual([10])
  })

  it('skips non-finite or missing values (NaN, Infinity, undefined key)', () => {
    useSparklineStore.getState().sample({
      of: { cvd_5m: NaN, delta_5m: Infinity },
      oi: null,
    })
    const buffers = useSparklineStore.getState().buffers
    expect(buffers.cvd_5m).toBeUndefined()
    expect(buffers.delta_5m).toBeUndefined()
  })
})

describe('sparklineStore — derived series', () => {
  it('imb_net_{tf} = buy_count - sell_count', () => {
    useSparklineStore.getState().sample({
      of: { imbalance_buy_count_5m: 7, imbalance_sell_count_5m: 3 },
      oi: null,
    })
    expect(useSparklineStore.getState().buffers.imb_net_5m).toEqual([4])
  })

  it('absorp_net_{tf} = buy - sell', () => {
    useSparklineStore.getState().sample({
      of: { absorption_buy_5m: 12, absorption_sell_5m: 5 },
      oi: null,
    })
    expect(useSparklineStore.getState().buffers.absorp_net_5m).toEqual([7])
  })

  it('derived series do not push when either side is non-finite', () => {
    useSparklineStore.getState().sample({
      of: { imbalance_buy_count_5m: 7 }, // sell_count missing -> NaN
      oi: null,
    })
    expect(useSparklineStore.getState().buffers.imb_net_5m).toBeUndefined()
  })

  it('oi_value reads from oi?.value', () => {
    useSparklineStore.getState().sample({ of: {}, oi: { value: 12345 } })
    expect(useSparklineStore.getState().buffers.oi_value).toEqual([12345])
  })

  it('oi_value is skipped when oi is null/undefined', () => {
    useSparklineStore.getState().sample({ of: {}, oi: null })
    expect(useSparklineStore.getState().buffers.oi_value).toBeUndefined()
  })
})

describe('sparklineStore — ring buffer cap (48 samples)', () => {
  it('caps at 48 and keeps the LATEST samples (FIFO drop of oldest)', () => {
    for (let i = 0; i < 50; i++) {
      useSparklineStore.getState().sample({ of: { cvd_5m: i }, oi: null })
    }
    const buf = useSparklineStore.getState().buffers.cvd_5m
    expect(buf).toHaveLength(48)
    // Oldest two values (0, 1) dropped; buffer starts at 2 and ends at 49.
    expect(buf[0]).toBe(2)
    expect(buf[buf.length - 1]).toBe(49)
  })
})
