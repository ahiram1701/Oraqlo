"""El canal de progreso de los flujos largos: `emit(tipo, datos)` (ver services.jobs)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

Emit = Callable[[str, dict[str, Any]], None]


def _noop(kind: str, data: dict[str, Any]) -> None:
    pass
