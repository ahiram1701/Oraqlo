"""Endpoints de la Práctica autónoma (/api/practice) y su tarea periódica.

Separado de app.py para que cada dominio de la API viva en su módulo. El estado se
comparte con la app a través de los objetos que recibe (servicio, jobs, scheduler).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from oraqlo.services.core import OraqloService
from oraqlo.services.jobs import JobRunner
from oraqlo.services.scheduler import PeriodicTask, Scheduler


class PracticeIn(BaseModel):
    auto: bool | None = None
    interval_min: float | None = Field(None, ge=5, le=24 * 60)


def practice_router(service: OraqloService, runner: JobRunner, scheduler: Scheduler) -> APIRouter:
    """Registra la tarea periódica de práctica en `scheduler` y devuelve sus rutas."""
    router = APIRouter()

    def practice_enabled() -> bool:
        return bool(service.store.settings.get("practice_auto", service.config.practice.auto))

    def practice_interval() -> timedelta:
        minutes = service.store.settings.get(
            "practice_interval_min", service.config.practice.interval_min
        )
        return timedelta(minutes=float(minutes))

    def submit_practice() -> None:
        if runner.active("practice") == 0:
            runner.submit_unique("practice", {})

    def finished_at() -> datetime | None:
        """Fin de la última pasada que salió bien (botón, CLI o planificador)."""
        value = service.store.settings.get("practice_last_run")
        return datetime.fromisoformat(value) if value else None

    scheduler.add(
        PeriodicTask(
            "practice", practice_interval, practice_enabled, submit_practice, last_done=finished_at
        )
    )

    cache: dict[str, object] = {}

    def practice_scores() -> tuple[str | None, dict]:
        """(consejo, duelos): recorren todo el ledger y la página los pide cada 30 s, así
        que se recalculan solo cuando el ledger o el modelo de práctica cambian."""
        from oraqlo.autopractice import calibration_advice, duels, practice_source

        ledger = service.store.ledger
        fallback = f"llm:{service.config.role('practica').model}"
        key = (id(ledger), ledger.version, fallback)
        if cache.get("key") != key:
            # Con comité, la Práctica registra a Oraqlo como `llm:comite`, no con el modelo del rol.
            source = practice_source(ledger, fallback)
            cache.update(key=key, value=(calibration_advice(ledger, source), duels(ledger)))
        return cache["value"]  # type: ignore[return-value]

    def practice_state() -> dict:
        from oraqlo.llm.websearch import OllamaWebClient

        advice, duel_list = practice_scores()
        last = scheduler.last_run("practice")
        upcoming = scheduler.next_run("practice") if practice_enabled() else None
        return {
            "auto": practice_enabled(),
            "interval_min": practice_interval().total_seconds() / 60,
            "last_run": last.isoformat() if last else None,
            "next_run": upcoming.isoformat() if upcoming else None,
            # Ya pasó y no corrió: el servidor estaba apagado o el PC dormido.
            "next_run_overdue": bool(upcoming and upcoming < datetime.now(UTC)),
            "running": runner.active("practice") > 0,
            # Sin la clave de Ollama, Práctica predice sin investigar (y acierta menos).
            "research": OllamaWebClient().is_available(),
            "advice": advice,
            "recent": runner.list(limit=20, kind="practice"),
            # El marcador. Los duelos pregunta a pregunta van aparte (/api/practice/duels):
            # esta respuesta se consulta a menudo y con ellos pesaba cientos de KB.
            "duels": {"summary": duel_list["summary"]} if duel_list else None,
        }

    @router.get("/api/practice")
    def practice_get() -> dict:
        return practice_state()

    @router.get("/api/practice/duels")
    def practice_duels_get() -> dict:
        """Pregunta a pregunta: quién se acercó más, Oraqlo o el mercado."""
        return practice_scores()[1]

    @router.put("/api/practice")
    def practice_put(body: PracticeIn) -> dict:
        if body.auto is not None:
            service.store.settings.set("practice_auto", body.auto)
        if body.interval_min is not None:
            service.store.settings.set("practice_interval_min", body.interval_min)
        return practice_state()

    @router.post("/api/practice/run", status_code=202)
    def practice_run() -> dict:
        if runner.active("practice"):
            raise HTTPException(409, "Ya hay una pasada de práctica en curso.")
        job_id = runner.submit_unique("practice", {})
        if job_id is None:  # otra petición se adelantó entre la comprobación y aquí
            raise HTTPException(409, "Ya hay una pasada de práctica en curso.")
        # Cuenta como la última pasada: la automática no se repite justo después.
        scheduler.mark("practice", datetime.now(UTC))
        return {"job_id": job_id}

    return router
