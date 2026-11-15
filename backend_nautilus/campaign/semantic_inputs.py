"""Preparación opt-in de ejemplos semánticos por días UTC, sin ejecución."""

from collections.abc import Callable
from dataclasses import dataclass

from .authoring import (
    AcceptanceExample,
    AcceptanceExamplesFile,
    _DATE_RE,
    _is_valid_calendar_date,
    load_acceptance_examples,
)
from .errors import AcceptanceExamplesInvalid
from .store import CampaignStore


@dataclass(frozen=True)
class ReplayDayWindow:
    """Fechas CLI inclusivas para un ejemplo original, sin reescribirlo."""

    example_id: str
    date_from: str
    date_to: str


@dataclass(frozen=True)
class SemanticInputs:
    """Ejemplos originales y ventanas IS; no constituye evidencia productiva."""

    examples_file: AcceptanceExamplesFile
    day_windows: tuple[ReplayDayWindow, ...]


def _previous_day(value: str) -> str:
    """Resta un día válido usando el calendario puro ya existente."""
    year, month, day = map(int, value.split("-"))
    if day > 1:
        day -= 1
    else:
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
        day = next(d for d in range(31, 27, -1)
                   if _is_valid_calendar_date(year, month, d))
    return f"{year:04d}-{month:02d}-{day:02d}"


def _replay_day_window(example: AcceptanceExample, *, path: str) -> ReplayDayWindow:
    """Convierte límites canónicos sin confiar en dataclasses construidos a mano."""
    message = (
        f"{path!r}: example {example.example_id!r} requires ASCII UTC-midnight "
        "[from, to) bounds with years 0001..9999; intraday windows are unsupported"
    )
    bounds = (example.window_from, example.window_to)
    for bound in bounds:
        if (not isinstance(bound, str) or not bound.isascii()
                or len(bound) != 20 or bound[10:] != "T00:00:00Z"
                or not _DATE_RE.fullmatch(bound[:10])):
            raise AcceptanceExamplesInvalid(message)
        year, month, day = map(int, bound[:10].split("-"))
        if year == 0 or not _is_valid_calendar_date(year, month, day):
            raise AcceptanceExamplesInvalid(message)
    if bounds[0] >= bounds[1]:
        raise AcceptanceExamplesInvalid(message)
    return ReplayDayWindow(example.example_id, bounds[0][:10], _previous_day(bounds[1][:10]))


def load_semantic_inputs(
    store: CampaignStore,
    *,
    campaign_id: str,
    path: str,
    expected_yaml_sha256: str,
    read_bytes: Callable[[str], bytes],
) -> SemanticInputs:
    """Valida días UTC [from, to) completos dentro del IS antes de ejecutar."""
    authored = load_acceptance_examples(
        path, expected_yaml_sha256=expected_yaml_sha256, read_bytes=read_bytes,
    )
    windows = []
    for example in authored.examples:
        window = _replay_day_window(example, path=path)
        store.assert_window_is_in_sample(
            campaign_id=campaign_id, window_from=window.date_from, window_to=window.date_to,
        )
        windows.append(window)
    return SemanticInputs(authored, tuple(windows))
