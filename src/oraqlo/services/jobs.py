"""JobRunner: trabajos largos en segundo plano, persistidos en SQLite.

Un análisis con panel tarda minutos; en el celular la pantalla se bloquea y la
conexión se corta. Por eso todo flujo largo es un *job*:
- su estado (queued → running → done/failed) vive en la tabla `jobs`;
- cada evento de progreso se guarda en `job_events` con número de secuencia,
  así un cliente que se reconecta pide "desde el evento N" y no pierde nada;
- el resultado final queda en `jobs.result` (y el informe en `runs`).

Al arrancar, los jobs que quedaron a medias (el proceso murió) se marcan como
fallidos con un motivo claro, en vez de quedarse "corriendo" para siempre.

Preguntar al usuario: si internet no basta, el flujo lanza `NeedsInput` y el job
termina («done») con un resultado de kind "questions". Así no ocupa un worker
mientras el usuario tarda en contestar y sobrevive a reinicios sin cambiar el
esquema. `answer()` lanza el job siguiente con las respuestas (o sin ellas, si
el usuario pulsó «Continuar sin responder»); puede volver a preguntar.

Cancelar es cooperativo: se marca el job y el siguiente evento de progreso que
emita el flujo lanza `JobCancelled`. Una llamada al modelo que ya está en curso
termina antes de que el job se detenga.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from typing import Any

from oraqlo.services.core import NeedsInput, OraqloService
from oraqlo.services.power import keep_awake
from oraqlo.store.db import dumps, loads

log = logging.getLogger(__name__)

TERMINAL = ("done", "failed", "cancelled")
CANCELLED_MSG = "Cancelado a petición del usuario."
INTERRUPTED_MSG = (
    "Se interrumpió porque Oraqlo se reinició mientras corría (por ejemplo, al "
    "actualizarse). Puedes reintentarlo."
)


class JobCancelled(BaseException):
    """Detiene un flujo cancelado. Hereda de BaseException a propósito: los flujos
    capturan `Exception` para degradar con aviso (p. ej. la investigación), y una
    cancelación no debe tratarse como un fallo recuperable."""


def _now() -> str:
    return datetime.now(UTC).isoformat()


class JobRunner:
    def __init__(self, service: OraqloService, workers: int = 2) -> None:
        self.service = service
        self.db = service.store.db
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="oraqlo-job")
        self._seq: dict[str, int] = {}
        self._cancel: set[str] = set()
        self._lock = threading.Lock()
        self._answering = threading.Lock()
        self.listeners: list[Callable[[dict], None]] = []  # se llaman al terminar un job
        self.handlers: dict[str, Callable[..., dict]] = {
            "forecast": service.ask_forecast,
            "full": service.ask_full,
            "goal": service.achieve_goal,
            "case": service.run_case,
            "practice": service.practice,
            "checkin": service.goal_checkin,
            "replan": service.goal_replan,
            "watch": service.watch_run,
            "resolve_check": service.resolve_check,
        }

    # ── ciclo de vida ─────────────────────────────────────────────────────

    def recover(self) -> int:
        """Marca como fallidos los jobs interrumpidos por un reinicio."""
        with self.db.tx() as conn:
            cur = conn.execute(
                "UPDATE jobs SET status = 'failed', finished_at = ?, error = ? "
                "WHERE status IN ('queued', 'running')",
                (_now(), INTERRUPTED_MSG),
            )
            return cur.rowcount

    def shutdown(self, wait: bool = False) -> None:
        self.pool.shutdown(wait=wait, cancel_futures=True)

    # ── API ───────────────────────────────────────────────────────────────

    def submit(self, kind: str, params: dict[str, Any] | None = None) -> str:
        if kind not in self.handlers:
            raise ValueError(f"Tipo de job desconocido: {kind!r}")
        params = params or {}
        job_id = str(uuid.uuid4())
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO jobs (id, kind, status, params) VALUES (?, ?, 'queued', ?)",
                (job_id, kind, dumps(params)),
            )
        self._start(job_id, kind, params)
        return job_id

    def submit_unique(self, kind: str, params: dict[str, Any] | None = None) -> str | None:
        """Como `submit`, pero solo si no hay otro de ese tipo en cola o en marcha.
        Mirar y encolar van en la misma transacción: dos peticiones a la vez (o el
        planificador y un toque del usuario) no lanzan dos pasadas. None si ya había."""
        if kind not in self.handlers:
            raise ValueError(f"Tipo de job desconocido: {kind!r}")
        params = params or {}
        job_id = str(uuid.uuid4())
        with self.db.tx() as conn:
            busy = conn.execute(
                "SELECT 1 FROM jobs WHERE kind = ? AND status IN ('queued', 'running') LIMIT 1",
                (kind,),
            ).fetchone()
            if busy:
                return None
            conn.execute(
                "INSERT INTO jobs (id, kind, status, params) VALUES (?, ?, 'queued', ?)",
                (job_id, kind, dumps(params)),
            )
        self._start(job_id, kind, params)
        return job_id

    def note_idle(self, kind: str, detail: dict[str, Any]) -> None:
        """Deja constancia de una pasada que no encontró nada que hacer. Las seguidas de un
        mismo día comparten fila (`passes`, `first_at`, `last_at`): cada 15 min serían 96."""
        now = _now()
        with self.db.tx() as conn:
            row = conn.execute(
                "SELECT id, result FROM jobs WHERE kind = ? ORDER BY created_at DESC, rowid DESC "
                "LIMIT 1",
                (kind,),
            ).fetchone()
            last = (loads(row["result"]) if row else None) or {}
            if last.get("idle") and str(last.get("first_at", ""))[:10] == now[:10]:
                result = {**last, **detail, "passes": int(last["passes"]) + 1, "last_at": now}
                conn.execute(
                    "UPDATE jobs SET result = ?, finished_at = ? WHERE id = ?",
                    (dumps(result), now, row["id"]),
                )
                return
            result = {**detail, "idle": True, "passes": 1, "first_at": now, "last_at": now}
            conn.execute(
                "INSERT INTO jobs (id, kind, status, result, started_at, finished_at) "
                "VALUES (?, ?, 'done', ?, ?, ?)",
                (str(uuid.uuid4()), kind, dumps(result), now, now),
            )

    def _start(self, job_id: str, kind: str, params: dict[str, Any]) -> None:
        future = self.pool.submit(self._run, job_id, kind, params)

        def report(f) -> None:  # lo que escape de _run no se pierde en un Future sin leer
            if not f.cancelled() and f.exception() is not None:
                log.error(
                    "Job %s (%s) terminó con un error interno", job_id, kind, exc_info=f.exception()
                )

        future.add_done_callback(report)

    def retry(self, job_id: str) -> str | None:
        """Relanza un job fallido o cancelado con el mismo tipo y parámetros."""
        job = self.get(job_id)
        if job is None or job["status"] not in ("failed", "cancelled"):
            return None
        return self.submit(job["kind"], job["params"])

    def answer(self, job_id: str, answers: dict[str, str] | None) -> str:
        """Reanuda un job que se pausó para preguntar. Devuelve el id del job nuevo.

        `answers`: {id de pregunta: respuesta}; None = «Continuar sin responder».
        Las preguntas sin respuesta quedan como supuestos explícitos. Lanza
        LookupError si el job no existe y ValueError si no está esperando respuesta.
        """
        with self._answering:  # dos toques seguidos no lanzan dos análisis
            return self._answer(job_id, answers)

    def _answer(self, job_id: str, answers: dict[str, str] | None) -> str:
        from oraqlo.research import ClarifyQuestion

        job = self.get(job_id)
        if job is None:
            raise LookupError(job_id)
        result = job.get("result") or {}
        if job["status"] != "done" or result.get("kind") != "questions":
            raise ValueError("Este análisis no está esperando respuestas.")
        if result.get("answered_by"):
            return str(result["answered_by"])
        checkpoint = dict(result.get("checkpoint") or {})
        given = {str(k): str(v).strip() for k, v in (answers or {}).items()}
        asked = [ClarifyQuestion.from_dict(q) for q in result.get("questions") or []]
        for q in asked:
            q.answer = given.get(q.id) or None
        checkpoint["clarifications"] = list(checkpoint.get("clarifications") or []) + [
            q.to_dict() for q in asked
        ]
        params = {
            **dict(result.get("params") or {}),
            "ask_user": True,
            "clarify": {"brief": checkpoint, "skip": answers is None},
        }
        new_id = self.submit(str(result.get("mode") or job["kind"]), params)
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE jobs SET result = ? WHERE id = ?",
                (dumps({**result, "answered_by": new_id}), job_id),
            )
        return new_id

    def cancel(self, job_id: str) -> dict | None:
        """Pide parar un job. Si aún no empezó, queda cancelado al instante."""
        job = self.get(job_id)
        if job is None or job["status"] in TERMINAL:
            return job
        with self._lock:
            self._cancel.add(job_id)
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE jobs SET status = 'cancelled', error = ?, finished_at = ? "
                "WHERE id = ? AND status = 'queued'",
                (CANCELLED_MSG, _now(), job_id),
            )
        return self.get(job_id)

    def get(self, job_id: str) -> dict | None:
        rows = self.db.query("SELECT * FROM jobs WHERE id = ?", (job_id,))
        return self._row(rows[0]) if rows else None

    def list(self, limit: int = 30, kind: str | None = None) -> list[dict]:
        if kind:
            rows = self.db.query(
                "SELECT * FROM jobs WHERE kind = ? ORDER BY created_at DESC LIMIT ?", (kind, limit)
            )
        else:
            rows = self.db.query("SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,))
        return [self._row(r, with_result=False) for r in rows]

    def active(self, kind: str | None = None) -> int:
        sql = "SELECT COUNT(*) FROM jobs WHERE status IN ('queued', 'running')"
        params: tuple = ()
        if kind:
            sql += " AND kind = ?"
            params = (kind,)
        return int(self.db.query(sql, params)[0][0])

    def events(self, job_id: str, after: int = 0) -> list[dict]:
        rows = self.db.query(
            "SELECT seq, at, type, data FROM job_events WHERE job_id = ? AND seq > ? ORDER BY seq",
            (job_id, after),
        )
        return [
            {"seq": r["seq"], "at": r["at"], "type": r["type"], "data": loads(r["data"])}
            for r in rows
        ]

    # ── interno ───────────────────────────────────────────────────────────

    @staticmethod
    def _row(r, with_result: bool = True) -> dict:
        data = {
            "id": r["id"],
            "kind": r["kind"],
            "status": r["status"],
            "params": loads(r["params"]),
            "error": r["error"],
            "run_id": r["run_id"],
            "created_at": r["created_at"],
            "started_at": r["started_at"],
            "finished_at": r["finished_at"],
        }
        if with_result:
            data["result"] = loads(r["result"])
        return data

    def _emit(self, job_id: str, kind: str, data: dict[str, Any]) -> None:
        with self._lock:
            if job_id in self._cancel and kind != "error":  # el error final siempre se guarda
                raise JobCancelled(job_id)
            seq = self._seq.get(job_id, 0) + 1
            self._seq[job_id] = seq
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO job_events (job_id, seq, type, data) VALUES (?, ?, ?, ?)",
                (job_id, seq, kind, dumps(data)),
            )

    def _finish(self, job_id: str, status: str, **fields: Any) -> None:
        """Marca el final del job. Si la BD falla, se reintenta una vez: un job que se
        queda «running» bloquea las actualizaciones y las pasadas de su tipo."""
        cols = {"status": status, "finished_at": _now(), **fields}
        sql = "UPDATE jobs SET " + ", ".join(f"{c} = ?" for c in cols) + " WHERE id = ?"
        for attempt in range(2):
            try:
                with self.db.tx() as conn:
                    conn.execute(sql, (*cols.values(), job_id))
                return
            except Exception:
                if attempt:
                    log.exception("No se pudo cerrar el job %s como %s", job_id, status)
                    raise
                time.sleep(1.0)

    def _run(self, job_id: str, kind: str, params: dict[str, Any]) -> None:
        keep_awake.acquire()  # que el PC no se suspenda a mitad de un análisis
        try:
            self._execute(job_id, kind, params)
        finally:
            keep_awake.release()

    def _execute(self, job_id: str, kind: str, params: dict[str, Any]) -> None:
        with self.db.tx() as conn:
            started = conn.execute(
                "UPDATE jobs SET status = 'running', started_at = ? "
                "WHERE id = ? AND status = 'queued'",
                (_now(), job_id),
            ).rowcount
        if not started:  # se canceló mientras esperaba turno
            with self._lock:
                self._cancel.discard(job_id)
            return
        emit = lambda k, d: self._emit(job_id, k, d)
        try:
            try:
                result = self.handlers[kind](**params, emit=emit)
            except NeedsInput as pause:  # pausa para preguntar: este tramo terminó bien
                result = pause.result
        except JobCancelled:
            with self.db.tx() as conn:
                conn.execute(
                    "UPDATE jobs SET status = 'cancelled', error = ?, finished_at = ? WHERE id = ?",
                    (CANCELLED_MSG, _now(), job_id),
                )
        except Exception as e:  # el fallo de un job se reporta, nunca tumba el servidor
            log.exception("Job %s (%s) falló", job_id, kind)
            message = f"{type(e).__name__}: {e}" if not str(e) else str(e)
            try:  # si esto falla (BD bloqueada...), el job tiene que acabar igual
                emit("error", {"msg": message})
            except Exception:
                log.exception("No se pudo guardar el evento de error del job %s", job_id)
            self._finish(job_id, "failed", error=message)
        else:
            run_id = result.get("run_id") if isinstance(result, dict) else None
            try:
                self._finish(job_id, "done", result=dumps(result), run_id=run_id)
            except Exception as e:  # p. ej. un resultado que no se puede guardar
                log.exception("No se pudo guardar el resultado del job %s", job_id)
                self._finish(job_id, "failed", error=f"No se pudo guardar el resultado: {e}")
        finally:
            with self._lock:
                self._seq.pop(job_id, None)
                self._cancel.discard(job_id)
        job = self.get(job_id)
        for listener in self.listeners:
            try:
                listener(job or {})
            except Exception:
                log.exception("Listener de job falló")
