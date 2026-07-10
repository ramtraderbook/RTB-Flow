/**
 * nautilusHelp — plain-language explanations for every control on the Nautilus
 * backtester form.
 *
 * The rule for every entry: say WHAT it does, then say WHEN you would change
 * it. A definition without a decision rule is useless to the person holding
 * the mouse.
 */

import type { ReactNode } from 'react'
import type { CacheMode, ExecutionMode, PlannerMode } from './nautilusDoctrine'

export interface OptionHelp {
  value: string
  /** Short label for the <option> element. */
  label: string
  /** One-line summary shown next to the selected value. */
  summary: string
  /** Full explanation shown in the tooltip / help drawer. */
  detail: string
  /** Concrete trigger for picking this value. */
  pickWhen: string
  disabled?: boolean
  disabledReason?: string
}

// ── Execution Mode ────────────────────────────────────────────────────────────

export const EXECUTION_MODE_OPTIONS: Record<ExecutionMode, OptionHelp> = {
  nautilus_trade_fill: {
    value: 'nautilus_trade_fill',
    label: 'Replay Nautilus — native fills',
    summary: 'The faithful one. Fills come from the simulated exchange.',
    detail:
      'Every aggTrade is replayed tick by tick. Indicators are built from those ticks, and orders are matched by the Nautilus SimulatedExchange exactly as they would be by the venue. Stop-loss and take-profit are submitted as real reduce-only bracket orders and fill intrabar, in true tick order. This is the only mode whose PnL is meant to resemble paper and real trading.',
    pickWhen: 'Always, unless you have a specific reason not to. This is the default and the only path to a VALIDATED result.',
  },
  compat_fixed_slippage: {
    value: 'compat_fixed_slippage',
    label: 'Replay compat — TradeSimulator',
    summary: 'Baseline fills with a fixed slippage. Never certified.',
    detail:
      'Indicators are still built from real ticks, but fills are simulated by the legacy TradeSimulator, which applies the fixed Slippage % you set above instead of matching against the book. The engine always labels this COMPAT, no matter how good the numbers look.',
    pickWhen:
      'You are reproducing a pre-Nautilus baseline, or you are diffing against a native run to find where the two fill engines disagree. Also required by the Cribado cache.',
  },
  nautilus_l2_fill: {
    value: 'nautilus_l2_fill',
    label: 'L2 book-aware fills',
    summary: 'Not implemented yet (Phase 5).',
    detail:
      'Would match orders against the reconstructed Level-2 order book, accounting for queue position and available depth at each price. The L2 recorder and reconstructor exist, but the fill model does not. Selecting this guarantees a BLOCKED result.',
    pickWhen: 'Never, for now.',
    disabled: true,
    disabledReason: 'Phase 5 — the fill model has not been built yet.',
  },
}

// ── Planner Mode ──────────────────────────────────────────────────────────────

export const PLANNER_MODE_INTRO: ReactNode = (
  <>
    Before a backtest runs, the <strong>actor planner</strong> reads your strategy and maps every
    indicator it references onto a Nautilus actor. Some indicators have no actor yet — the
    liquidation feed, and the pulling / spoofing / layering detectors of Module 3.2. Planner Mode
    decides what happens when your strategy asks for one of those.
  </>
)

export const PLANNER_MODE_OPTIONS: Record<PlannerMode, OptionHelp> = {
  strict: {
    value: 'strict',
    label: 'strict — refuse to run',
    summary: 'Aborts if any indicator has no actor.',
    detail:
      'The run does not start. You get a list of the unsupported indicators instead of a result. Nothing is silently approximated.',
    pickWhen:
      'You are validating a finalist before paper trading and you want proof that the strategy uses only indicators the engine can actually compute.',
  },
  warn: {
    value: 'warn',
    label: 'warn — run, but do not certify',
    summary: 'Runs anyway, and caps the result at EXPERIMENTAL.',
    detail:
      'The run proceeds with a reduced plan. Unsupported indicators produce no value, and the engine marks the run as WARNING, which demotes the result to EXPERIMENTAL even if every fidelity gate passes. Honest: you may look, you may not promote.',
    pickWhen: 'Exploring. You want to see whether the rest of the thesis produces anything before you invest in porting an indicator.',
  },
  compat: {
    value: 'compat',
    label: 'compat — load everything, warn quietly',
    summary: 'Loads all actors; unsupported indicators become advisory notes.',
    detail:
      'The full canonical actor plan is loaded and the unsupported indicators are downgraded to informational warnings. The dangerous part: a condition on an unsupported indicator reads as no-value, so the strategy can appear to "run fine" while one of its legs never evaluates.',
    pickWhen:
      'Rarely. Debugging the planner itself, or comparing plans. If you pick this to make a warning go away, you are lying to yourself.',
  },
}

// ── Cache Mode ────────────────────────────────────────────────────────────────

export const CACHE_MODE_OPTIONS: Record<CacheMode, OptionHelp> = {
  none: {
    value: 'none',
    label: 'No cache — fresh replay',
    summary: 'Replays every tick. Slow, honest, promotable.',
    detail:
      'Reads the aggTrades files and replays each trade through the indicator actors. This is the only path that can produce a VALIDATED result, and the only one whose PnL means anything.',
    pickWhen: 'Validating a finalist. Any time the number matters.',
  },
  nautilus_native: {
    value: 'nautilus_native',
    label: 'Cribado — cached snapshots (SCREENING only)',
    summary: 'Fast filter. Answers "does it fire?" and nothing else.',
    detail:
      'Evaluates the strategy against pre-computed 5-minute indicator snapshots instead of replaying ticks. Exits are decided at bar close, so PnL and win rate are approximate by design — this is a known, accepted gap, not a bug. Requires Execution Mode = Replay compat, and a cache already built for the date range.',
    pickWhen:
      'You are screening dozens or hundreds of candidates and you only need to know which ones generate signals at all. Never rank by the PnL it reports.',
  },
}

// ── Numeric and boolean fields ────────────────────────────────────────────────

export interface FieldHelp {
  title: string
  detail: string
  pickWhen: string
}

export const FIELD_HELP: Record<string, FieldHelp> = {
  capital: {
    title: 'Capital (USDT)',
    detail:
      'The starting equity of the simulated account. Position sizes in your strategy are percentages of this number, so it changes both the absolute PnL and, through sizing, which trades are even affordable.',
    pickWhen: 'Set it to the account size you actually intend to trade. A backtest on 100.000 USDT tells you nothing about a 500 USDT account.',
  },
  leverage: {
    title: 'Leverage',
    detail:
      'Multiplies buying power and, symmetrically, the speed at which a drawdown becomes a liquidation. The engine models liquidation and will mark the run as liquidated if the account is wiped.',
    pickWhen: 'Match the leverage you would set on the venue. Raising it to make a backtest look better is how accounts die.',
  },
  slippagePct: {
    title: 'Slippage %',
    detail:
      'A fixed penalty applied to the fill price of every order, in percent. It only exists in the compat fill model — under native fills the engine matches against real ticks and ignores this field entirely.',
    pickWhen: 'Only when Execution Mode is Replay compat. Otherwise it does nothing, and the form will tell you so.',
  },
  feesPct: {
    title: 'Taker fee %',
    detail:
      'The fee charged when your order crosses the spread and takes liquidity. Market entries, stop-loss market exits, and every exit under the legacy bar-close model are takers.',
    pickWhen: 'Set it to your actual Binance futures fee tier. The default 0,055% is the standard taker rate.',
  },
  makerFeesPct: {
    title: 'Maker fee %',
    detail:
      'The fee charged when your order rests on the book and provides liquidity. Under native bracket exits, a take-profit is submitted as a resting LIMIT order, so it fills as a maker and is charged this cheaper rate. Nautilus charges the true liquidity side per fill.',
    pickWhen:
      'Set it to your fee tier whenever you run native bracket exits. Leaving it at the taker rate quietly understates the PnL of every take-profit.',
  },
  maxTicks: {
    title: 'Max Ticks',
    detail:
      'Stops the replay after N trade ticks per day. It exists so a developer can smoke-test that the pipeline runs end to end in seconds instead of hours.',
    pickWhen:
      'Only for smoke tests. Any value above zero truncates the market and permanently caps the result at EXPERIMENTAL. Leave it empty for every run whose numbers you intend to read.',
  },
  latencyMs: {
    title: 'Latency (ms)',
    detail:
      'Models the round trip between your machine and the venue. At the default of zero, your orders reach the exchange the instant the signal fires — an advantage no real account has ever had. Raising it delays every submission and cancellation against the tick stream.',
    pickWhen:
      'After a finalist comes back VALIDATED. Re-run it at 30–80 ms. An edge that evaporates at 50 ms was never an edge; it was a measurement of your zero-latency assumption.',
  },
  insertLatencyMs: {
    title: 'Extra submit latency (ms)',
    detail: 'Added on top of the base latency, for order submissions only. Models a venue that accepts orders more slowly than it cancels them.',
    pickWhen: 'Fine-tuning a latency stress test. Leave at zero unless you are modelling a specific venue asymmetry.',
  },
  cancelLatencyMs: {
    title: 'Extra cancel latency (ms)',
    detail: 'Added on top of the base latency, for order cancellations only. A slow cancel is how a bracket order fills on the wrong side.',
    pickWhen: 'Fine-tuning a latency stress test. Leave at zero unless you are modelling a specific venue asymmetry.',
  },
  imbalanceWarmupDays: {
    title: 'Imbalance warmup (days)',
    detail:
      'Replays this many days of aggTrades before the start date, purely to seed the imbalance calculator so it is not cold on day one. It does not extend the backtest window; no trades are taken during warmup.',
    pickWhen:
      'When your strategy leans on imbalance and your window starts abruptly. If you are screening against a cache, this must match the value the cache was built with, or the numbers will not line up.',
  },
  legacyBarExits: {
    title: 'Legacy bar exits',
    detail:
      'Reverts stop-loss and take-profit to the old heuristic: instead of filling intrabar in true tick order, exits resolve at the close of each 5-minute bar by walking low, then high, then close. This was the behaviour before ADR-0009.',
    pickWhen:
      'Only to reproduce a backtest recorded before the native-bracket flip, or to isolate whether an exit discrepancy comes from the exit model. Live trading still runs the legacy model, so this is also how you approximate today\'s live exit behaviour.',
  },
  parityReport: {
    title: 'Parity report',
    detail:
      'Runs the native fills alongside the compat model and adds a divergence diagnostic to the metrics. If the two disagree beyond tolerance, the engine downgrades the result to BLOCKED rather than let you trust a number it cannot reconcile.',
    pickWhen: 'When you suspect the fill engines disagree, or as a paranoid final check on a strategy about to go to paper.',
  },
  cacheDir: {
    title: 'Cache directory',
    detail: 'Where the Cribado snapshots live on disk. Build it with scripts/build_cache_nautilus.py.',
    pickWhen: 'Leave the default unless you keep several caches side by side.',
  },
}

// ── The ladder, explained once, at the top of the form ────────────────────────

export const LADDER_INTRO: ReactNode = (
  <>
    <p style={{ margin: '0 0 6px' }}>
      A strategy earns the right to trade real money by climbing four rungs, and each rung answers a
      different question.
    </p>
    <ol style={{ margin: 0, paddingLeft: 16, lineHeight: 1.6 }}>
      <li>
        <strong>Cribado</strong> — does it generate signals at all? Fast, and its PnL is meaningless.
      </li>
      <li>
        <strong>Validación</strong> — what would it actually have earned? Slow, tick by tick, honest.
      </li>
      <li>
        <strong>Paper</strong> — does it survive a live feed?
      </li>
      <li>
        <strong>Real</strong> — does it survive your own money?
      </li>
    </ol>
    <p style={{ margin: '6px 0 0' }}>
      This page covers the first two. The badge on every result tells you which rung it belongs to.
    </p>
  </>
)
