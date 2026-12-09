"""Endpoints de preguntar, casos e informes (/api/ask, /api/cases, /api/runs)."""

from __future__ import annotations

import json
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field

from oraqlo.casefile import CaseError, case_to_dict, parse_case, template_json
from oraqlo.services.core import OraqloService
from oraqlo.services.jobs import JobRunner
from oraqlo.store.db import dumps, loads


class AskIn(BaseModel):
    question: str = Field(min_length=3, max_length=2000)
    mode: Literal["forecast", "full", "goal"] = "forecast"
    horizon_days: int = Field(90, ge=1, le=3650)
    research: bool = True


class CaseRunIn(BaseModel):
    case: dict[str, Any]
    research: bool = False


class CaseSaveIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    case: dict[str, Any]


def cases_router(service: OraqloService, runner: JobRunner) -> APIRouter:
    router = APIRouter()

    @router.post("/api/ask", status_code=202)
    def ask(body: AskIn) -> dict:
        params = {
            "question" if body.mode != "goal" else "goal": body.question,
            "horizon_days": body.horizon_days,
            "research": body.research,
            "ask_user": True,  # si internet no basta, pausa y te pregunta
        }
        return {"job_id": runner.submit(body.mode, params)}

    @router.get("/api/cases/template")
    def case_template() -> dict:
        return json.loads(template_json())

    @router.post("/api/cases/validate")
    def case_validate(body: CaseRunIn) -> dict:
        try:
            return {"ok": True, "case": case_to_dict(parse_case(body.case))}
        except CaseError as e:
            return {"ok": False, "error": str(e)}

    @router.post("/api/cases/run", status_code=202)
    def case_run(body: CaseRunIn) -> dict:
        try:
            parse_case(body.case)
        except CaseError as e:
            raise HTTPException(422, str(e)) from e
        return {"job_id": runner.submit("case", {"case": body.case, "research": body.research})}

    @router.get("/api/cases")
    def cases_list() -> list[dict]:
        rows = service.store.db.query(
            "SELECT id, name, updated_at FROM cases ORDER BY updated_at DESC"
        )
        return [dict(r) for r in rows]

    @router.get("/api/cases/{case_id}")
    def cases_get(case_id: str) -> dict:
        rows = service.store.db.query("SELECT * FROM cases WHERE id = ?", (case_id,))
        if not rows:
            raise HTTPException(404, "Caso no encontrado")
        return {**dict(rows[0]), "data": loads(rows[0]["data"])}

    @router.put("/api/cases/{case_id}")
    def cases_put(case_id: str, body: CaseSaveIn) -> dict:
        try:
            parse_case(body.case)
        except CaseError as e:
            raise HTTPException(422, str(e)) from e
        with service.store.db.tx() as conn:
            conn.execute(
                "INSERT INTO cases (id, name, data) VALUES (?, ?, ?) ON CONFLICT(id) DO UPDATE "
                "SET name = excluded.name, data = excluded.data, updated_at = datetime('now')",
                (case_id, body.name, dumps(body.case)),
            )
        return {"id": case_id}

    @router.delete("/api/cases/{case_id}", status_code=204)
    def cases_delete(case_id: str) -> None:
        with service.store.db.tx() as conn:
            conn.execute("DELETE FROM cases WHERE id = ?", (case_id,))

    @router.get("/api/runs")
    def runs_list(limit: int = Query(50, ge=1, le=2000)) -> list[dict]:
        rows = service.store.db.query(
            "SELECT id, kind, title, created_at FROM runs ORDER BY created_at DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in rows]

    def run_or_404(run_id: str) -> dict:
        rows = service.store.db.query("SELECT * FROM runs WHERE id = ?", (run_id,))
        if not rows:
            raise HTTPException(404, "Ejecución no encontrada")
        return {**dict(rows[0]), "data": loads(rows[0]["data"])}

    @router.get("/api/runs/{run_id}")
    def runs_get(run_id: str) -> dict:
        return run_or_404(run_id)

    @router.get("/api/runs/{run_id}/report.md")
    def runs_report(run_id: str) -> PlainTextResponse:
        run = run_or_404(run_id)
        filename = service.report_filename(run)
        return PlainTextResponse(
            run["data"].get("markdown", ""),
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return router
