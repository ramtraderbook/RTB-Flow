"""Mounted-route publisher for the Data/Lab split contract.

The expected table is the independent static fixture. This module only reads
the already mounted application and must not rewrite that fixture.

Newer FastAPI stores each ``include_router`` as ``_IncludedRouter``. Those
nodes have no ``path`` and are absent from an OpenAPI-only listing, so walking
``app.routes`` or the schema drops mounted HTTP and websocket routes. The
framework-supported effective route contexts are the mounted table, in include
order, including low-priority routes and routes excluded from the schema.
"""

from __future__ import annotations


ROUTE_TABLE_PROGRAM = (
    "import json; from backend.main import app; "
    "from backend.tests.route_signature import route_signature; "
    "print(json.dumps(route_signature(app)))"
)


def route_signature(app) -> list[list]:
    """Return ``[type name, mounted path, sorted methods]`` for every mounted route."""
    return [entry for route in app.routes for entry in _entries(route)]


def _entries(route) -> list[list]:
    contexts = getattr(route, "effective_route_contexts", None)
    if not callable(contexts):
        return [_direct(route)]
    entries = [_from_context(ctx) for ctx in contexts()]
    low_priority = getattr(route, "effective_low_priority_routes", None)
    if callable(low_priority):
        entries.extend(_from_context(ctx) for ctx in low_priority())
    return entries


def _direct(route) -> list:
    return [
        type(route).__name__,
        route.path,
        sorted(getattr(route, "methods", None) or []),
    ]


def _from_context(ctx) -> list:
    original = ctx.original_route
    path = ctx.path or getattr(getattr(ctx, "starlette_route", None), "path", "")
    methods = ctx.methods if ctx.methods else getattr(original, "methods", None)
    return [type(original).__name__, path, sorted(methods or [])]
