# Judgment Day tanda 5: triage of the round-1 warnings at HEAD 886ce067

The parent triaged these rows using the explorer evidence (task mx8ylts9) and the L22–L24 commits.

| id | status | basis / plan |
|---|---|---|
| A-507, B-507, B-505 | FIXED | eb2b7d02: `inject_oi_live` takes exact floats only (L23; the poller passes `float(...)`). L24 threading test 17b2be1b. |
| A-516 | FIXED | a23b5977: NetPositions events must be exact dicts (L23). A dict subclass is rejected with TypeError. |
| A-518, A-519, A-520, A-521, A-522, B-504 | FIXED | L24 commits 2bed24d1, 24546cc2, 87cd4253, 8476c749, 5068710d, 56f1bec0, 719573e8, 886ce067; `l24_call_audit.md` is COMPLETE. |
| B-506, B-508 | NOT-A-DEFECT (L23) | The domain is narrowed to what production passes: a list of exact dicts. Group 1 confirms that the production callers pass a list or dict. |
| A-506, A-511, A-512, A-523 | NOT-A-DEFECT (L18/L20/L23) | Out-of-domain or unreachable inputs (negative OI keys, a kline row missing `low`, a non-int count, 10**5000) fail closed. They raise before any state change. Only the message or timing differs, outside the production domain. |
| A-504, B-501 | OPEN, group 1 | The OI host reads the whole slot state on every tick. Fix: a cheap primitive getter for the period and warning flag. |
| A-505 | OPEN, group 1 | OI startup builds a second reference actor and rereads the lookup data. Fix: reuse the already loaded lookup. |
| A-514, A-515, B-509 | OPEN, group 1 | Funding and NetPositions rebuild (Funding unpickles) their cached result on every read. Fix: hold the cached Python result object and return that same object, as the Python actor does. This fixes both the shared-object parity and the 11× slowdown. |
| B-502, B-503 | OPEN, group 2 | Restore must validate the funding cached state and the NetPositions labels and pending rows. Reject atomically. |
| A-510 | OPEN, group 2 | On a cold engine, `vwap_state()` returns values where Python raises MissingSimTimeError. Fix: raise the same error. |
| A-508, A-509, A-513, A-517 | OPEN, group 3 | Precision above 2^53 (OI live bucket, NetPositions sampling, GeneralAccumulators p99, Footprint i128 seconds). These inputs are unreachable (timestamps around the year 285,000; counts above 9e15). Fix: fail closed, per L18/L20, instead of silently diverging. |
