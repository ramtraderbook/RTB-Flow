# Generator Replay recovery

Associated fresh Replay runs write a launch record and a terminal receipt in the
Nautilus results tracking area. After restart an intact terminal receipt permits
status/result reconstruction; promotion still passes the existing generator gates.
A run without a terminal receipt is `interrupted`: its process may have survived,
so the system does not restart it. Hashes detect accidental corruption, not a
malicious writer with filesystem access; this is the same local trust boundary as
live artifacts.

Associated launches with the same identity join an existing non-terminal Replay
under a process-local lock. An ambiguous tracked run also prevents a second
launch; terminal runs permit a new explicit launch. This lock does not coordinate
multiple independent backend processes.

The browser stores the association and window/economics locally. It checks the
server association before resuming polling. A lost launch response remains
ambiguous and must not trigger automatic relaunch. Local storage is browser-local,
not a cross-browser job coordinator.

New associated launches record a filename-only snapshot of requested OI and
liquidation days. `present_unverified` is not content validation or proof the
process consumed the files; `partial`, `absent`, and `unknown` describe the
snapshot, not PnL, edge, parity or promotion. Old runs and caches remain unknown.
