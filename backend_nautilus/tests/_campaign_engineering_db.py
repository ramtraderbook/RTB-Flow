"""Provisiona solo una SQLite descartable de ingenieria y le instala barreras.

No copia bases, no abre otras bases y no cambia el codigo de producto. El padre
crea la base de corrida llamando `provision_engineering_database`; este modulo
no lo hace al importarse.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from backend_nautilus.campaign.states import TRANSITIONS, CampaignState
from backend_nautilus.campaign.store import CampaignStore

ENGINEERING_DB_DIR = Path("results") / "b12-engineering" / "db"
ENGINEERING_ID_PREFIX = "b12-engfix-"
ENGINEERING_FIXTURE_CLASS = "b12-engineering"
ENGINEERING_LOGIC_LABEL = "[b12-engineering; NON-PROMOTABLE] "
GUARD_NAMES = (
    "b12_eng_campaign_insert", "b12_eng_campaign_update",
    "b12_eng_candidate_insert", "b12_eng_candidate_update",
    "b12_eng_transition_insert", "b12_eng_transition_update",
)
_PAPER = "engineering database refuses paper-or-later advancement"
_CAMPAIGN = "engineering database refuses unlabeled campaign"
_CANDIDATE = "engineering database refuses unlabeled candidate"
_SUFFIX = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
_DB_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\.db\Z")
_DIR = ("results", "b12-engineering", "db")


class EngineeringDbRefused(ValueError):
    """La ruta no es una base de ingenieria nueva y aislada."""


def paper_and_later_states() -> tuple[str, ...]:
    """Estados de aprobacion paper y todos los posteriores, segun la tabla oficial."""
    state = CampaignState.APPROVED_FOR_PAPER
    found: list[str] = []
    seen: set[CampaignState] = set()
    while state not in seen:
        seen.add(state)
        found.append(state.value)
        nxt = [item for item in TRANSITIONS[state] if item is not CampaignState.CANDIDATE_REJECTED]
        if not nxt:
            break
        if len(nxt) != 1:
            raise EngineeringDbRefused("ambiguous paper successor")
        state = nxt[0]
    return tuple(found)


def engineering_campaign_id(suffix: str) -> str:
    return _eid(suffix)


def engineering_candidate_id(suffix: str) -> str:
    return _eid(suffix)


def label_engineering_brief(brief_json: str) -> str:
    """Antepone el prefijo exacto a logic, sin claves ajenas a StrategyBrief."""
    if not isinstance(brief_json, str):
        raise EngineeringDbRefused("brief_json must be text")
    try:
        payload = json.loads(brief_json)
    except json.JSONDecodeError as exc:
        raise EngineeringDbRefused("brief_json must be a JSON object") from exc
    if not isinstance(payload, dict):
        raise EngineeringDbRefused("brief_json must be a JSON object")
    logic = payload.get("logic")
    if not isinstance(logic, str) or not logic.strip() or logic.startswith(ENGINEERING_LOGIC_LABEL):
        raise EngineeringDbRefused("logic must be nonempty original text")
    payload["logic"] = ENGINEERING_LOGIC_LABEL + logic
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def provision_engineering_database(destination: Path | str, *, isolated_root: Path | str) -> Path:
    """Crea una base nueva, inicializa el schema oficial e instala las barreras."""
    root = _root(isolated_root)
    dest = _destination(destination, root, must_exist=False)
    _mkdir(dest, root)
    dest = _destination(destination, root, must_exist=False)
    with CampaignStore(str(dest)) as store:
        store.ensure_schema()
        _install(store._conn)
        present = {row[0] for row in store._conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")}
        if not set(GUARD_NAMES) <= present:
            raise EngineeringDbRefused("engineering guards were not installed")
    return dest


def expected_guard_definitions() -> dict[str, str]:
    """Texto exacto de cada trigger, el mismo que queda en sqlite_master.sql."""
    quoted = ",".join("'" + state + "'" for state in paper_and_later_states())
    paper = f"NEW.state IN ({quoted})"
    to_paper = f"NEW.to_state IN ({quoted})"
    label = ENGINEERING_LOGIC_LABEL.replace("'", "''")
    brief_ok = (
        "typeof(json_extract(NEW.brief_json, '$.logic')) = 'text' "
        f"AND substr(json_extract(NEW.brief_json, '$.logic'), 1, length('{label}')) = '{label}' "
        f"AND length(trim(substr(json_extract(NEW.brief_json, '$.logic'), length('{label}') + 1))) > 0"
    )
    paper_msg = "'" + _PAPER + "'"
    campaign_msg = "'" + _CAMPAIGN + "'"
    candidate_msg = f"CASE WHEN {paper} THEN '{_PAPER}' ELSE '{_CANDIDATE}' END"
    rows = (
        ("b12_eng_campaign_insert", "INSERT", "campaigns", f"NOT ({_id_ok('campaign_id')}) OR NOT ({brief_ok})", campaign_msg),
        ("b12_eng_campaign_update", "UPDATE", "campaigns", f"NEW.campaign_id != OLD.campaign_id OR NOT ({brief_ok})", campaign_msg),
        ("b12_eng_candidate_insert", "INSERT", "campaign_candidates", f"{paper} OR NOT ({_id_ok('candidate_id')})", candidate_msg),
        ("b12_eng_candidate_update", "UPDATE", "campaign_candidates", f"{paper} OR NEW.candidate_id != OLD.candidate_id OR NOT ({_id_ok('candidate_id')})", candidate_msg),
        ("b12_eng_transition_insert", "INSERT", "campaign_transitions", to_paper, paper_msg),
        ("b12_eng_transition_update", "UPDATE", "campaign_transitions", to_paper, paper_msg),
    )
    return {
        name: f"CREATE TRIGGER {name} BEFORE {event} ON {table} WHEN {when} BEGIN SELECT RAISE(ABORT, {message}); END"
        for name, event, table, when, message in rows
    }


def verify_engineering_guards(db_path: Path | str, *, isolated_root: Path | str) -> None:
    """Relee, sin escribir, que cada trigger coincida con su definicion esperada."""
    dest = _destination(db_path, _root(isolated_root), must_exist=True)
    conn = sqlite3.connect(dest.as_uri() + "?mode=ro", uri=True)
    try:
        rows = dict(conn.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger' AND name LIKE 'b12_eng_%'"))
        if rows != expected_guard_definitions():
            raise EngineeringDbRefused("engineering guard definitions differ after schema reopen")
    finally:
        conn.close()


def _eid(suffix: str) -> str:
    if not isinstance(suffix, str) or _SUFFIX.fullmatch(suffix) is None:
        raise EngineeringDbRefused("engineering id suffix refused")
    return ENGINEERING_ID_PREFIX + suffix


def _root(isolated_root: Path | str) -> Path:
    root = Path(isolated_root)
    if not root.is_absolute() or _linked(root) or not root.is_dir():
        raise EngineeringDbRefused("isolated_root must be a real absolute directory")
    return root


def _linked(path: Path) -> bool:
    try:
        checker = getattr(path, "is_junction", None)
        return path.is_symlink() or bool(checker and checker())
    except OSError as exc:
        raise EngineeringDbRefused("engineering database refuses an unreadable path") from exc


def _exists(path: Path) -> bool:
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise EngineeringDbRefused("engineering database refuses an unreadable path") from exc
    return True


def _destination(destination: Path | str, root: Path, *, must_exist: bool) -> Path:
    raw = Path(destination)
    if any(part == ".." for part in raw.parts):
        raise EngineeringDbRefused("engineering database refuses a destination outside results/b12-engineering/db")
    dest = raw if raw.is_absolute() else root / raw
    if any(part == ".." for part in dest.parts):
        raise EngineeringDbRefused("engineering database refuses a destination outside results/b12-engineering/db")
    try:
        rel = dest.relative_to(root)
    except ValueError as exc:
        raise EngineeringDbRefused("engineering database refuses a destination outside the isolated root") from exc
    if rel.parts[:3] != _DIR or len(rel.parts) != 4 or _DB_NAME.fullmatch(rel.name) is None:
        raise EngineeringDbRefused("engineering database refuses a destination outside results/b12-engineering/db")
    current = root
    for part in rel.parts[:-1]:
        current = current / part
        if _exists(current) and (_linked(current) or not current.is_dir()):
            raise EngineeringDbRefused("engineering database refuses a link or junction outside the isolated root")
    sidecars = (dest, Path(str(dest) + "-wal"), Path(str(dest) + "-shm"))
    if must_exist:
        if _linked(dest) or not dest.is_file():
            raise EngineeringDbRefused("engineering database refuses a missing guard target")
        return dest
    if any(_exists(item) or _linked(item) for item in sidecars):
        raise EngineeringDbRefused("engineering database refuses an existing destination")
    return dest


def _mkdir(dest: Path, root: Path) -> None:
    current = root
    for part in dest.parent.relative_to(root).parts:
        current = current / part
        if _exists(current):
            if _linked(current) or not current.is_dir():
                raise EngineeringDbRefused("engineering database refuses a link or junction outside the isolated root")
            continue
        current.mkdir()


def _id_ok(column: str) -> str:
    suffix = f"substr(NEW.{column}, 12)"
    return (
        f"substr(NEW.{column}, 1, 11) = 'b12-engfix-' AND length(NEW.{column}) BETWEEN 12 AND 75 "
        f"AND {suffix} NOT GLOB '*[^A-Za-z0-9_-]*' AND instr({suffix}, char(10)) = 0 AND instr({suffix}, char(13)) = 0"
    )


def _install(conn: sqlite3.Connection) -> None:
    for statement in expected_guard_definitions().values():
        conn.execute(statement)
