# WU4F Evidence Revision Recipe

This record is non-self-referential: this recipe, `tasks.md`, and `apply-progress.md` are excluded from the source scope and final payload.

The source scope is the ordered UTF-8 byte list of these repository-relative paths:

1. `CLAUDE.md`
2. `backend_nautilus/tests/test_l2_documentation.py`
3. `docs/NAUTILUS_BACKTESTER_USAGE.md`
4. `docs/NAUTILUS_L2_FILLS_P1_3_DESIGN_SPIKE.md`
5. `docs/NAUTILUS_STATUS.md`

For each path, record `{bytes,path,sha256}`. Serialize the list with `json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')`. The evidence revision is SHA-256 of those canonical bytes. Record the resulting hash outside this recipe.

For the WU4F correction, count the four documentation diffs, the complete focused documentation test, and this recipe as physical work; exclude this recipe, `tasks.md`, and `apply-progress.md` from the hash input to avoid recursion. The counted work MUST remain at or below 400 physical lines.

Microscopic status-correction accounting: 2 status-row replacements + 12 compact focused-guard lines + 2 recipe replacement lines = 16/400.
Cumulative PR4F accounting: prior 301 physical lines + 16 status-correction lines = 317/400.
