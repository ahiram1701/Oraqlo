"""Piezas que comparten los routers de la API."""

from __future__ import annotations

from fastapi import HTTPException, Request

LOCAL_ONLY = (
    "Esto solo se puede cambiar desde el PC donde corre Oraqlo. Ábrelo allí desde el menú Inicio."
)


def _message(e: Exception) -> str:
    """Texto de un error para el usuario: str(KeyError) añade comillas de más."""
    return str(e.args[0]) if e.args else str(e)


def require_local(request: Request) -> None:
    """Claves y ajustes del sistema: solo desde el propio PC, nunca por la tailnet."""
    if request.state.identity.via != "local":
        raise HTTPException(403, LOCAL_ONLY)
