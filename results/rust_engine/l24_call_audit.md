# L24 call audit — INCOMPLETE

This is a work-in-progress inventory, not evidence that the whole engine is borrow-safe. Calls are classified only where the input contract has been checked; remaining `getattr`, `extract`, `get_item`, casts and other calls still require a complete line-by-line audit.

| File:line | Operation | Input/guard | Status |
|---|---|---|---|
| `lib.rs:348,353` | funding pickle dumps/loads | Indicators constructed from Rust numeric/string primitives; these calls occur outside explicit `slf.borrow_mut()` scopes. | FIXED (borrow-free; nested cached state still needs audit) |
| `lib.rs:406,411,448-449` | checkpoint pickle encode/decode and reducer | Explicit borrow dropped before encode; decoding and reducer run without an engine borrow. | FIXED (borrow-free) |
| `flow_ema.rs:31-32,51` | builtin format/dict get | `NativeEngineActor.on_data` checks exact `str` timeframe, exact `dict` and keys and builtin numeric delta. Direct-engine contract still needs review. | C-level-only for guarded host |
| `volume_profile.rs:36-43,171-172` | datetime parse/subtraction/format | Rust-owned date `String`; host `_seed` checks seed dates are exact `str`. | C-level-only for guarded host |
| `delta.rs:28` | dict `.get` and `float` conversion | `_seed_all` checks exact `list`, exact `dict`, exact `str` keys and builtin scalar values before either calculator is seeded. | C-level-only for guarded host; direct-engine calls remain unaudited |
| `absorption.rs:21,26,28` | dict `.get`, `int`/`float` | Exact list, dict, string keys, builtin scalar values, str timeframe and int replay timestamp. | C-level-only, guard at native_engine_actor.py:322 |
| `imbalance.rs:79-99` | integer/float conversion, item access, sort and arithmetic | Host accepts caller-provided warmup rows; exact-type guard not established. | UNRESOLVED |
| `cvd.rs:100` | row `.get` | Host converts selected fields; exact row type guard not established. | UNRESOLVED |
| `net_positions.rs:38-42` | numeric conversion | Input type and borrow boundary require audit. | UNRESOLVED |
| `funding.rs:22-23,50-68,83` | builtin conversions, event get and pickle | Live entry/restore borrow and payload validation require separate review. | UNRESOLVED |
| `vwap_multiperiod.rs:146-160,206-207,271-273,306-309` | datetime and exception construction | Datetime inputs are numeric primitives; exception import/construction and mutable seed inputs require audit. | UNRESOLVED |
| `lib.rs:38-40,90` | operator/datetime and dict copy | Input types/borrow scope need checking. | UNRESOLVED |
| `trapped.rs:52` | list sort | Element type and borrow scope need checking. | UNRESOLVED |
| `volume_profile.rs:27-33` | exception import/construction | Error class is Python-defined; exact runtime path needs review. | UNRESOLVED |

Additional results from scoped search for `getattr`, `extract`, `cast`, `get_item`, `str` and `repr` have not yet been individually classified.
