# Campaign pipeline: current intake safety

The existing strategy approval CLI stages validated YAML under its configured results root. Full Campaign orchestration integration is still pending; staging does not itself launch or approve a Campaign.

For `start`, supply `--strategy-name` as a single portable filename without the `.yaml` extension. Path separators, Windows reserved names and invalid filename characters are rejected, as are symlink destinations. An unsafe target returns exit code 2 with `unsafe strategy artifact` on stderr before approval state is created. A YAML hash mismatch also exits 2 before state creation, with `YAML hash does not match staged candidate` on stderr. The results root must be controlled by the operator and not modified concurrently by untrusted processes.
