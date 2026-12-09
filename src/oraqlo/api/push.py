"""Endpoints de las notificaciones Web Push (/api/push)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from oraqlo.services.push import PushService
from oraqlo.store.settings import SettingsStore


class PushSubIn(BaseModel):
    endpoint: str
    keys: dict[str, str]
    expirationTime: float | None = None


class EndpointIn(BaseModel):
    endpoint: str


def push_router(push: PushService, settings: SettingsStore) -> APIRouter:
    router = APIRouter()

    @router.get("/api/push/key")
    def push_key() -> dict:
        return {"public_key": push.public_key()}

    @router.post("/api/push/subscribe", status_code=201)
    def push_subscribe(body: PushSubIn, request: Request) -> dict:
        try:
            push.subscribe(body.model_dump(), request.state.identity.login)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
        return {"devices": push.count()}

    @router.post("/api/push/unsubscribe")
    def push_unsubscribe(body: EndpointIn) -> dict:
        push.unsubscribe(body.endpoint)
        return {"devices": push.count()}

    @router.post("/api/push/test")
    def push_test() -> dict:
        """Solo Web Push (los avisos de Windows tienen su propia prueba): así el
        resultado dice la verdad sobre los dispositivos."""
        sent, error = push.send_web(
            "Oraqlo", "Las notificaciones funcionan en este dispositivo.", "/ajustes", tag="test"
        )
        if not sent:
            raise HTTPException(409, error or "Ningún dispositivo recibió el aviso.")
        return {"delivered": sent}

    @router.get("/api/push/status")
    def push_status(endpoint: str = "") -> dict:
        return {
            "subscribed": bool(endpoint) and push.is_subscribed(endpoint),
            "devices": push.count(),
            "last_error": settings.get("push.last_error"),
        }

    return router
