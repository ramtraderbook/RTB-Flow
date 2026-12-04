# Isolated dispatcher feasibility

This is not a production engine or parity proof. `dispatch` accepts a prebound tuple and an opaque tick, calls each Python callback synchronously, and propagates the first exception without calling the remaining suffix. It has no engine object and therefore holds no engine borrow while calling Python. Reentrant dispatch is exercised by the tests.

For N host callbacks the wrapper adds one Python-to-Rust entry and N Rust-to-Python host calls compared with calling the same N host callbacks directly from Python. Any host-to-engine PyO3 calls remain: the mixed test explicitly counts two inner Python-to-Rust primitive calls in addition to the one outer dispatch and three host calls. This wrapper alone adds crossings rather than eliminating them; no timing or throughput conclusion follows.

Extras and Velocity are a candidate pair, not a proven fused primitive pair: the current host applies Extras writes and publishes its snapshot before later callbacks, and Velocity writes its own results in order. A fusion that computes both before Extras publication could change reentrant observation and exception-prefix behavior. This probe does not establish a safe production fusion, ordering, real-tick parity, or S1/S2 completion.

Build using the project's locked PyO3 versions, offline, with a matching Python interpreter and `CARGO_TARGET_DIR` confined to this directory. `test_probe.py` loads the Windows debug DLL directly; no venv installation is performed.
