"""Endpoints de los trabajos largos y su progreso por SSE (/api/jobs)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from oraqlo.services.jobs import TERMINAL, JobRunner


class AnswerIn(BaseModel):
    """Respuestas a las preguntas de un análisis en pausa; None = continuar sin responder."""

    answers: dict[str, Annotated[str, Field(max_length=2000)]] | None = Field(None, max_length=20)


def jobs_router(runner: JobRunner) -> APIRouter:
    router = APIRouter()

    def job_or_404(job_id: str) -> dict:
        job = runner.get(job_id)
        if job is None:
            raise HTTPException(404, "Job no encontrado")
        return job

    @router.get("/api/jobs")
    def jobs_list(limit: int = Query(30, ge=1, le=500), kind: str | None = None) -> list[dict]:
        return runner.list(limit=limit, kind=kind)

    @router.get("/api/jobs/{job_id}")
    def jobs_get(job_id: str) -> dict:
        return job_or_404(job_id)

    @router.post("/api/jobs/{job_id}/cancel")
    def jobs_cancel(job_id: str) -> dict:
        job = runner.cancel(job_id)
        if job is None:
            raise HTTPException(404, "Trabajo no encontrado")
        return job

    @router.post("/api/jobs/{job_id}/retry", status_code=202)
    def jobs_retry(job_id: str) -> dict:
        job_or_404(job_id)
        new_id = runner.retry(job_id)
        if new_id is None:
            raise HTTPException(409, "Solo se puede reintentar un trabajo que falló o se canceló.")
        return {"job_id": new_id}

    @router.post("/api/jobs/{job_id}/answer", status_code=202)
    def jobs_answer(job_id: str, body: AnswerIn) -> dict:
        try:
            return {"job_id": runner.answer(job_id, body.answers)}
        except LookupError as e:
            raise HTTPException(404, "Trabajo no encontrado") from e
        except ValueError as e:
            raise HTTPException(409, str(e)) from e

    @router.get("/api/jobs/{job_id}/events")
    async def jobs_events(job_id: str, request: Request, after: int = 0) -> StreamingResponse:
        # Fuera del bucle de eventos: espera al cerrojo de la BD (p. ej. durante un backup).
        await asyncio.to_thread(job_or_404, job_id)
        last_id = request.headers.get("last-event-id")
        cursor = int(last_id) if last_id and last_id.isdigit() else after

        async def stream() -> AsyncIterator[str]:
            nonlocal cursor
            yield "retry: 3000\n\n"
            idle = 0.0
            while True:
                if await request.is_disconnected():
                    return
                # SQLite es síncrono (y comparte cerrojo con los backups): fuera del
                # bucle de eventos, para no congelar las demás peticiones.
                events = await asyncio.to_thread(runner.events, job_id, cursor)
                for ev in events:
                    cursor = ev["seq"]
                    payload = json.dumps(ev["data"], ensure_ascii=False)
                    # "error" es el evento nativo de EventSource (cortes): se renombra.
                    kind = "job_error" if ev["type"] == "error" else ev["type"]
                    yield f"id: {ev['seq']}\nevent: {kind}\ndata: {payload}\n\n"
                job = await asyncio.to_thread(runner.get, job_id) or {}
                pending = await asyncio.to_thread(runner.events, job_id, cursor)
                if job.get("status") in TERMINAL and not pending:
                    final = {
                        "status": job["status"],
                        "error": job.get("error"),
                        "run_id": job.get("run_id"),
                    }
                    yield f"event: end\ndata: {json.dumps(final, ensure_ascii=False)}\n\n"
                    return
                if events:
                    idle = 0.0
                else:
                    idle += 0.4
                    if idle >= 15:
                        idle = 0.0
                        yield ": keepalive\n\n"
                await asyncio.sleep(0.4)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return router
