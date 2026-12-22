"""Endpoints de las predicciones, la vigilancia, las opciones y la calibración."""

from __future__ import annotations

import json
import threading
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from oraqlo.api.common import _message, require_local
from oraqlo.services.core import OraqloService
from oraqlo.services.jobs import JobRunner
from oraqlo.services.serialize import forecast_json, ledger_to_csv, resolved_json


class ResolveIn(BaseModel):
    outcome: str = Field(min_length=1)


class OptionsIn(BaseModel):
    markets: bool | None = None
    decompose: bool | None = None
    reference: bool | None = None
    supervisor: bool | None = None
    series: bool | None = None
    watch: bool | None = None
    watch_interval_hours: float | None = Field(None, ge=1, le=24 * 30)
    watch_daily_budget: int | None = Field(None, ge=0, le=100)
    watch_min_gap_hours: float | None = Field(None, ge=0, le=24 * 7)
    watch_alert_points: float | None = Field(None, ge=1, le=100)
    propose_results: bool | None = None


class WatchIn(BaseModel):
    enabled: bool


def ledger_router(service: OraqloService, runner: JobRunner) -> APIRouter:
    router = APIRouter()

    @router.get("/api/ledger")
    def ledger() -> dict:
        return service.ledger_view()

    @router.get("/api/ledger/overdue")
    def ledger_overdue() -> dict:
        return {"count": len(service.overdue_forecasts())}

    @router.get("/api/ledger.csv", include_in_schema=False)
    def ledger_csv() -> Response:
        stamp = datetime.now().strftime("%Y-%m-%d")
        return Response(
            ledger_to_csv(service.store.ledger),
            media_type="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="oraqlo-predicciones-{stamp}.csv"'
            },
        )

    @router.get("/api/backup.json", include_in_schema=False)
    def backup_json() -> Response:
        """Copia de seguridad: predicciones (con su Brier) y objetivos, en un JSON que
        Ajustes → Importar vuelve a cargar sin duplicar."""
        from oraqlo.store.legacy import BACKUP_PREFIX, export_backup

        now = datetime.now()
        data = export_backup(
            service.store.ledger, service.store.goals.list_all(), now.isoformat(timespec="seconds")
        )
        return Response(
            json.dumps(data, ensure_ascii=False, indent=2),
            media_type="application/json; charset=utf-8",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="{BACKUP_PREFIX}-{now.strftime("%Y-%m-%d")}.json"'
                )
            },
        )

    @router.get("/api/ledger/{forecast_id}")
    def ledger_detail(forecast_id: str) -> dict:
        """Una predicción completa (con sus supuestos), abierta o resuelta."""
        ledger = service.store.ledger
        for f in ledger.open_forecasts:
            if f.id == forecast_id:
                return {**forecast_json(f), "status": "open"}
        for r in ledger.resolved_forecasts:
            if r.forecast.id == forecast_id:
                return {**resolved_json(r), "status": "resolved"}
        raise HTTPException(404, f"No hay una predicción con id {forecast_id}")

    @router.post("/api/ledger/{forecast_id}/resolve")
    def ledger_resolve(forecast_id: str, body: ResolveIn) -> dict:
        try:
            return {"resolved": service.resolve(forecast_id, body.outcome)}
        except KeyError as e:
            raise HTTPException(404, _message(e)) from e
        except ValueError as e:
            raise HTTPException(422, str(e)) from e

    @router.post("/api/ledger/{forecast_id}/proposal/reject", status_code=204)
    def ledger_reject_proposal(forecast_id: str) -> None:
        try:
            service.reject_proposal(forecast_id)
        except KeyError as e:
            raise HTTPException(404, _message(e)) from e

    @router.delete("/api/ledger/open/{forecast_id}", status_code=204)
    def ledger_discard(forecast_id: str) -> None:
        try:
            service.discard(forecast_id)
        except KeyError as e:
            raise HTTPException(404, _message(e)) from e

    @router.delete("/api/ledger/resolved/{forecast_id}", status_code=204)
    def ledger_delete_resolved(forecast_id: str) -> None:
        try:
            service.delete_resolved(forecast_id)
        except KeyError as e:
            raise HTTPException(404, _message(e)) from e

    @router.put("/api/ledger/{forecast_id}/watch")
    def ledger_watch(forecast_id: str, body: WatchIn) -> dict | None:
        try:
            return service.set_watch(forecast_id, body.enabled)
        except KeyError as e:
            raise HTTPException(404, _message(e)) from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @router.post("/api/watch/run", status_code=202)
    def watch_run() -> dict:
        if runner.active("watch"):
            raise HTTPException(409, "Ya hay una revisión de vigilancia en curso.")
        if not service.watch_due():
            raise HTTPException(
                409, "Ahora no toca revisar nada (o se acabó el presupuesto de hoy)."
            )
        job_id = runner.submit_unique("watch", {})
        if job_id is None:
            raise HTTPException(409, "Ya hay una revisión de vigilancia en curso.")
        return {"job_id": job_id}

    @router.get("/api/options")
    def options_get() -> dict:
        return service.options()

    @router.put("/api/options", dependencies=[Depends(require_local)])
    def options_put(body: OptionsIn) -> dict:
        return service.set_options(body.model_dump(exclude_none=True))

    @router.get("/api/calibration")
    def calibration(
        kind: Literal["prevision", "objetivo", "panel", "practica"] | None = None,
        model: str | None = None,
        days: int | None = Query(None, ge=1, le=36500),
    ) -> dict:
        return service.calibration(kind=kind, model=model or None, days=days)

    evaluate_lock = threading.Lock()
    evaluate_cache: dict[str, Any] = {}

    @router.get("/api/evaluate")
    def evaluate_view() -> dict:
        from oraqlo.evaluate import evaluate

        # Caro con mucho historial: solo se recalcula cuando el ledger cambia, y una vez
        # aunque lo pidan a la vez el celular y el PC.
        ledger = service.store.ledger
        with evaluate_lock:
            key = (id(ledger), ledger.version)
            if evaluate_cache.get("key") != key:
                evaluate_cache.update(key=key, value=evaluate(ledger))
            return evaluate_cache["value"]

    return router
