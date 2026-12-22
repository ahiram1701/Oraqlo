"""Endpoints de los objetivos (/api/goals)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from oraqlo.api.common import _message
from oraqlo.goaltrack import MILESTONE_STATUSES, GoalTracker, GoalTrackError
from oraqlo.services.core import OraqloService
from oraqlo.services.jobs import JobRunner
from oraqlo.services.serialize import goal_json


class CheckinIn(BaseModel):
    note: str = Field(min_length=1, max_length=2000)


class MilestoneIn(BaseModel):
    status: str


class GoalEditIn(BaseModel):
    goal: str | None = Field(None, min_length=1, max_length=500)
    deadline: str | None = None  # AAAA-MM-DD


class MilestoneEditIn(BaseModel):
    text: str | None = Field(None, min_length=1, max_length=300)
    target_date: str | None = None  # AAAA-MM-DD
    status: str | None = None


class CloseIn(BaseModel):
    achieved: bool


def goals_router(service: OraqloService, runner: JobRunner) -> APIRouter:
    router = APIRouter()

    def tracker() -> GoalTracker:
        return GoalTracker(service.store.goals, service.store.ledger)

    def goal_or_404(goal_id: str):
        try:
            return service.store.goals.get(goal_id)
        except KeyError as e:
            raise HTTPException(404, _message(e)) from e

    @router.get("/api/goals")
    def goals_list() -> list[dict]:
        return [goal_json(g) for g in reversed(service.store.goals.list_all())]

    @router.get("/api/goals/{goal_id}")
    def goals_get(goal_id: str) -> dict:
        return goal_json(goal_or_404(goal_id))

    @router.post("/api/goals/{goal_id}/checkin", status_code=202)
    def goals_checkin(goal_id: str, body: CheckinIn) -> dict:
        goal_or_404(goal_id)
        return {"job_id": runner.submit("checkin", {"goal_id": goal_id, "note": body.note})}

    @router.post("/api/goals/{goal_id}/replan", status_code=202)
    def goals_replan(goal_id: str) -> dict:
        goal_or_404(goal_id)
        return {"job_id": runner.submit("replan", {"goal_id": goal_id})}

    @router.put("/api/goals/{goal_id}/milestones/{index}")
    def goals_milestone(goal_id: str, index: int, body: MilestoneIn) -> dict:
        goal_or_404(goal_id)
        if body.status not in MILESTONE_STATUSES:
            raise HTTPException(422, f"Estado inválido; válidos: {MILESTONE_STATUSES}")
        try:
            tracker().set_milestone(goal_id, index, body.status)
        except (GoalTrackError, IndexError, ValueError) as e:
            raise HTTPException(422, str(e)) from e
        return goal_json(service.store.goals.get(goal_id))

    @router.patch("/api/goals/{goal_id}")
    def goals_edit(goal_id: str, body: GoalEditIn) -> dict:
        goal_or_404(goal_id)
        try:
            tracker().edit(goal_id, goal=body.goal, deadline=body.deadline)
            if body.deadline is not None:
                service.sync_goal_watch(goal_id)
        except GoalTrackError as e:
            raise HTTPException(422, str(e)) from e
        return goal_json(service.store.goals.get(goal_id))

    @router.patch("/api/goals/{goal_id}/milestones/{index}")
    def goals_milestone_edit(goal_id: str, index: int, body: MilestoneEditIn) -> dict:
        goal_or_404(goal_id)
        try:
            if body.text is not None or body.target_date is not None:
                tracker().edit_milestone(
                    goal_id, index, text=body.text, target_date=body.target_date
                )
            if body.status is not None:
                tracker().set_milestone(goal_id, index, body.status)
        except GoalTrackError as e:
            raise HTTPException(422, str(e)) from e
        return goal_json(service.store.goals.get(goal_id))

    @router.post("/api/goals/{goal_id}/close")
    def goals_close(goal_id: str, body: CloseIn) -> dict:
        goal_or_404(goal_id)
        try:
            resolved = tracker().close(goal_id, body.achieved)
        except Exception as e:
            raise HTTPException(422, str(e)) from e
        return {"goal": goal_json(service.store.goals.get(goal_id)), "resolved": resolved}

    @router.delete("/api/goals/{goal_id}", status_code=204)
    def goals_delete(goal_id: str) -> None:
        goal_or_404(goal_id)
        tracker().delete(goal_id)
        service.forget_goal_watch(goal_id)

    return router
