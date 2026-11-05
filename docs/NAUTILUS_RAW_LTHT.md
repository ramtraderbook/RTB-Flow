# Raw L2 LTHT actor

`LTHTActor` is a standalone, SCREENING-only, non-promotable actor. It is not registered or wired to replay or live; integration and parity verification are deferred to T9. Deliver callbacks on the owning Nautilus loop.

Each full book is strictly validated and classified using `RawWallTracker` and exchange event time. Observed wall age is not individual order lifetime, identity, intent, institutional participation or a guarantee of reliability. A wall reappearing within two seconds follows the tracker's existing removal-time restart; at or beyond two seconds it restarts at reappearance. The legacy classification boundaries are 120, 600 and 1800 seconds. Levels retain exact prices and legacy entry fields; channel bounds require LTHT walls on both sides.

A gap, missing data, malformed/crossed book or non-increasing timestamp invalidates continuity and publishes unknown (`None`) for every key. The next valid snapshot seeds history without a confident signal; the following valid snapshot computes normally. Stop clears state. Every snapshot is processed; there is no visual throttle.
