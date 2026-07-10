/**
 * Tests for exportNautilus.js
 *
 * Coverage:
 * - TRADE_COLUMNS header order matches trades.json schema
 * - tradesToCsv: single trade row has raw numeric values (not European format)
 * - tradesToCsv: null fields produce empty string cells
 * - tradesToCsv: string values containing commas are properly escaped
 * - metricsToJson: round-trip preserves object structure
 * - downloadBlob: creates an anchor, sets href/download, calls click + revokeObjectURL
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import {
  TRADE_COLUMNS,
  tradesToCsv,
  tradesCsvFilename,
  metricsToJson,
  downloadBlob,
} from './exportNautilus'

// ─── Fixtures ─────────────────────────────────────────────────────────────────

const SAMPLE_TRADE = {
  id: 'trade-001',
  strategy_name: 'momentum_long',
  direction: 'LONG',
  entry_time: 1741651200000,
  entry_price: 95432.5,
  exit_time: 1741654800000,
  exit_price: 96100.0,
  exit_reason: 'TP1',
  pnl_gross: 6.675,
  pnl_net: 6.485,
  pnl_pct: 0.699,
  duration_seconds: 3600,
  max_favorable: 720.5,
  max_adverse: -120.0,
  convergence_score: 4,
  market_mode: 'TRENDING_BULLISH',
  position_size_usdt: 1000.0,
  leverage: 5,
  is_partial: false,
}

// ─── Tests ────────────────────────────────────────────────────────────────────

describe('TRADE_COLUMNS', () => {
  it('starts with id, strategy_name, direction and ends with leverage, is_partial', () => {
    expect(TRADE_COLUMNS[0]).toBe('id')
    expect(TRADE_COLUMNS[1]).toBe('strategy_name')
    expect(TRADE_COLUMNS[2]).toBe('direction')
    expect(TRADE_COLUMNS[TRADE_COLUMNS.length - 2]).toBe('leverage')
    expect(TRADE_COLUMNS[TRADE_COLUMNS.length - 1]).toBe('is_partial')
  })

  it('contains all 19 expected fields', () => {
    const expected = [
      'id', 'strategy_name', 'direction', 'entry_time', 'entry_price',
      'exit_time', 'exit_price', 'exit_reason', 'pnl_gross', 'pnl_net',
      'pnl_pct', 'duration_seconds', 'max_favorable', 'max_adverse',
      'convergence_score', 'market_mode', 'position_size_usdt', 'leverage',
      'is_partial',
    ]
    expect(TRADE_COLUMNS).toEqual(expected)
  })
})

describe('tradesToCsv', () => {
  it('header row matches TRADE_COLUMNS order', () => {
    const csv = tradesToCsv([])
    const headerLine = csv.split('\r\n')[0]
    expect(headerLine).toBe(TRADE_COLUMNS.join(','))
  })

  it('numeric values are raw (not European formatted)', () => {
    const csv = tradesToCsv([SAMPLE_TRADE])
    const lines = csv.split('\r\n')
    expect(lines).toHaveLength(2)
    const cells = lines[1].split(',')
    // entry_price is at index 4 — should be "95432.5", NOT "95.432,5"
    const entryPriceIdx = TRADE_COLUMNS.indexOf('entry_price')
    expect(cells[entryPriceIdx]).toBe('95432.5')
    // pnl_net at its index
    const pnlNetIdx = TRADE_COLUMNS.indexOf('pnl_net')
    expect(cells[pnlNetIdx]).toBe('6.485')
  })

  it('null fields produce empty string cells', () => {
    const tradeWithNulls = { ...SAMPLE_TRADE, max_adverse: null, convergence_score: null }
    const csv = tradesToCsv([tradeWithNulls])
    const cells = csv.split('\r\n')[1].split(',')
    const maxAdverseIdx = TRADE_COLUMNS.indexOf('max_adverse')
    const csIdx = TRADE_COLUMNS.indexOf('convergence_score')
    expect(cells[maxAdverseIdx]).toBe('')
    expect(cells[csIdx]).toBe('')
  })

  it('string values with commas are double-quoted and escaped', () => {
    const tradeWithComma = { ...SAMPLE_TRADE, exit_reason: 'TP,1' }
    const csv = tradesToCsv([tradeWithComma])
    expect(csv).toContain('"TP,1"')
  })

  it('produces only header row when trades array is empty', () => {
    const csv = tradesToCsv([])
    const lines = csv.split('\r\n')
    expect(lines).toHaveLength(1)
    expect(lines[0]).toBe(TRADE_COLUMNS.join(','))
  })

  // FIX-2 / B-003: a tagged export carries provenance columns so the trust level
  // travels with the file once it is separated from the UI.
  it('appends result_class and execution_mode columns when meta is provided', () => {
    const csv = tradesToCsv([SAMPLE_TRADE], {
      result_class: 'SCREENING',
      execution_mode: 'compat_fixed_slippage',
    })
    const lines = csv.split('\r\n')
    const header = lines[0].split(',')
    expect(header[header.length - 2]).toBe('result_class')
    expect(header[header.length - 1]).toBe('execution_mode')
    const cells = lines[1].split(',')
    expect(cells[cells.length - 2]).toBe('SCREENING')
    expect(cells[cells.length - 1]).toBe('compat_fixed_slippage')
  })

  it('omitting meta preserves the exact legacy schema', () => {
    expect(tradesToCsv([]).split('\r\n')[0]).toBe(TRADE_COLUMNS.join(','))
  })
})

describe('tradesCsvFilename', () => {
  it('prefixes a SCREENING run', () => {
    expect(tradesCsvFilename('momentum_long', 'SCREENING')).toBe(
      'SCREENING_momentum_long_trades.csv',
    )
  })

  it('does not prefix a VALIDATED run', () => {
    expect(tradesCsvFilename('momentum_long', 'VALIDATED')).toBe('momentum_long_trades.csv')
  })

  it('falls back to "backtest" when the strategy is missing', () => {
    expect(tradesCsvFilename(undefined, 'VALIDATED')).toBe('backtest_trades.csv')
  })
})

describe('metricsToJson', () => {
  it('round-trips a metrics object through JSON.stringify', () => {
    const metrics = {
      total_pnl: 123.45,
      win_rate: 55.0,
      by_exit_reason: { TP1: { count: 3 } },
    }
    const json = metricsToJson(metrics)
    expect(JSON.parse(json)).toEqual(metrics)
  })

  it('uses 2-space indentation', () => {
    const json = metricsToJson({ a: 1 })
    expect(json).toBe('{\n  "a": 1\n}')
  })
})

describe('downloadBlob', () => {
  let mockUrl
  let mockAnchor
  let createObjectURLSpy
  let revokeObjectURLSpy

  beforeEach(() => {
    mockUrl = 'blob:http://localhost/test-blob-url'
    mockAnchor = { href: '', download: '', click: vi.fn() }

    createObjectURLSpy = vi.fn(() => mockUrl)
    revokeObjectURLSpy = vi.fn()

    global.URL.createObjectURL = createObjectURLSpy
    global.URL.revokeObjectURL = revokeObjectURLSpy

    vi.spyOn(document, 'createElement').mockReturnValue(mockAnchor)
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('sets anchor href to the blob URL and triggers click', () => {
    downloadBlob('trades.csv', 'col1,col2\r\na,b', 'text/csv')
    expect(createObjectURLSpy).toHaveBeenCalledOnce()
    expect(mockAnchor.href).toBe(mockUrl)
    expect(mockAnchor.download).toBe('trades.csv')
    expect(mockAnchor.click).toHaveBeenCalledOnce()
  })

  it('revokes the object URL after clicking', () => {
    downloadBlob('metrics.json', '{}', 'application/json')
    expect(revokeObjectURLSpy).toHaveBeenCalledWith(mockUrl)
  })
})
