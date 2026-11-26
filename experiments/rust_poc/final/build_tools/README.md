# Windows isolated build preparation — execution disabled

This package is a static path preflight, **not a safe build runner**. It never launches Cargo, Python tests, or child processes. Do not interpret a successful preflight as permission to build. No resource controls or monitoring are implemented.

On an independent Windows host, provision separate existing absolute directories for an experimental source copy, offline Cargo dependencies, target output, temporary files, an isolated test Python installation, and the product tree. Never use a product venv as an output or test environment. Include all product locations in a separate assessment: the single `--product` argument cannot prove that multiple product installations are protected. Transfer only reviewed source files and separately provisioned dependencies; exclude credentials, secret files, and user configuration. Do not copy the repository wholesale.

Run the static check with a trusted Python interpreter:

```text
python verify_paths.py --source C:\isolated\source --deps C:\isolated\deps --target C:\isolated\target --temp C:\isolated\temp --python C:\isolated\python --product C:\product
```

The paths are illustrative and must exist. The check rejects overlap and visible reparse points, but cannot establish physical isolation: volume aliases, hard links, network mounts, races after checking, hidden product locations, and dependency contents require independent verification. It does not inspect secrets or verify the Python executable. Run it again after any path change; it cannot eliminate time-of-check/time-of-use races.

The intended command, **not executable from this package**, is `cargo build --release --locked --offline --jobs 1`. A future independently reviewed Windows runner must establish isolated Cargo home, target, temp and Python, verify offline dependencies and absence of secrets, check CPU/RAM pressure, create a job object with an effective process-tree memory cap, below-normal priority and affinity, verify those controls, and continuously monitor them. Monitoring failure or excessive pressure must terminate only its own job and fail closed. None of these requirements is demonstrated here. No build or test is authorized by a successful static check.
