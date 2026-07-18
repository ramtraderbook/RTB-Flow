"""Feature adapters (volume profile, session structure, flow/volatility).

`volume_profile.py` is the ONLY module in this package allowed to touch
`backend_nautilus` — via a LAZY import inside its cache-adapter function body
(design.md §3). Populated starting Batch 2.
"""
from __future__ import annotations
