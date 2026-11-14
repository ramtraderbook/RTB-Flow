# Campaign pipeline: current intake safety

Smoke and Cribado reject boolean, missing or non-integer `total_trades` as technical errors, not financial failures. Reports recheck the linked artifact bytes and activity count; Cribado also checks its minted YAML binding and the recorded result class and signal flag. Missing or inconsistent evidence prevents the report from rendering. Existing zero-count behavior and Replay thresholds remain unchanged.

The revised Campaign coordinator projects parameters from the same staged YAML bytes whose hash it verifies; its existing candidate-specific owner checkpoint continues to bind parameters, YAML, semantic, economics and window hashes. This is not financial approval. The legacy multi-candidate bundle repair is deferred.

The existing strategy approval CLI stages validated YAML under its configured results root. Full Campaign orchestration integration is still pending; staging does not itself launch or approve a Campaign.

For `start`, supply `--strategy-name` as a single portable filename without the `.yaml` extension. Path separators, Windows reserved names and invalid filename characters are rejected, as are symlink destinations. An unsafe target returns exit code 2 with `unsafe strategy artifact` on stderr before approval state is created. A YAML hash mismatch also exits 2 before state creation, with `YAML hash does not match staged candidate` on stderr. The results root must be controlled by the operator and not modified concurrently by untrusted processes.
