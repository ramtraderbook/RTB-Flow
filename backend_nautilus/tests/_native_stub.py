"""Shared lightweight stubs for kernel-less native-strategy harnesses."""
from __future__ import annotations

from types import SimpleNamespace


def open_order(client_order_id, *, is_closed=False, **attrs):
    """Order-like stub carrying the typed ``client_order_id`` production reads.

    Nautilus ``Order`` always exposes ``client_order_id``; the routine-cancel
    guard (``_cancel_routine_bracket_order``) records it BEFORE calling
    ``cancel_order`` so the async cancel event is recognised as routine.
    """
    return SimpleNamespace(
        client_order_id=client_order_id, is_closed=is_closed, **attrs
    )
