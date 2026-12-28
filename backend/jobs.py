"""Single-process scheduler. Each organization has a separate physical database."""

import json
import logging
import random
import sqlite3
import threading
import uuid
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import app as core
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import Column, Integer, MetaData, String, Table, Text, select
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout

metadata = MetaData()
jobs = Table(
    "metadata_async_job",
    metadata,
    Column("id", String, primary_key=True),
    Column("status", String),
    Column("attempts", Integer),
    Column("payload", Text),
)
_lock = threading.RLock()
_changed = threading.Condition(_lock)
_claimed = set()


def read(db, job_id):
    with _lock:
        jobs.create(db, checkfirst=True)
        with db.connect() as c:
            row = c.execute(select(jobs.c.payload).where(jobs.c.id == job_id)).scalar()
    if row is None:
        raise HTTPException(404, "任务不存在")
    return json.loads(row)


def write(db, p, expected=None):
    p["updated_at"] = core.now()
    query = jobs.update().where(jobs.c.id == p["task_id"])
    if expected is not None:
        state, attempt = expected
        query = query.where(jobs.c.status == state, jobs.c.attempts == attempt)
    with db.begin() as c:
        return (
            c.execute(
                query.values(
                    status=p["status"],
                    attempts=p["attempts"],
                    payload=json.dumps(p, ensure_ascii=False),
                )
            ).rowcount
            == 1
        )


def execute(p):
    if p["kind"] == "analysis" and p["input"].get("mode") == "demo":
        from integrations import execute_analysis

        return execute_analysis(p["input"])
    if p["kind"] != "report":
        raise HTTPException(422, "无效任务类型")
    return {
        "report": core.report(
            **{
                k: v
                for k, v in p["input"].items()
                if k in ("start_period", "end_period", "currency")
            }
        ),
        "format": "markdown",
    }


def transient_read(p, exc):
    if p["kind"] != "report":
        return False
    cause = exc.orig if isinstance(exc, DBAPIError) else exc
    if isinstance(cause, sqlite3.OperationalError):
        return (getattr(cause, "sqlite_errorcode", 0) or 0) & 255 in (
            sqlite3.SQLITE_BUSY,
            sqlite3.SQLITE_LOCKED,
        )
    return isinstance(exc, DBAPIError) and (
        getattr(cause, "sqlstate", None) or getattr(cause, "pgcode", None)
    ) in ("40001", "40P01")


def failure(p, exc):
    if isinstance(exc, (TimeoutError, PoolTimeout)) or (
        isinstance(exc, HTTPException) and exc.status_code in (408, 504)
    ):
        return {
            "code": "timeout_unknown",
            "message": "执行超时，结果待核对，不自动重放",
        }
    if p["kind"] == "analysis":
        return {
            "code": "outcome_unknown",
            "message": "分析未正常返回，请先核对任务和审计记录",
        }
    code = (
        "dependency_unavailable"
        if isinstance(exc, HTTPException) and exc.status_code == 503
        else "execution_failed"
    )
    return {"code": code, "message": "任务执行失败，请检查依赖及输入"}


def backoff(attempt):
    ceiling = min(2.0, 0.2 * 2 ** (attempt - 1))
    return random.uniform(ceiling / 2, ceiling)


def organization(db, p):
    # Pre-upgrade tenant jobs lack this field. The identity layer names tenant files by UUID.
    if "organization" in p:
        return p["organization"]
    try:
        return str(uuid.UUID(Path(db.url.database or "").stem))
    except ValueError:
        return "local-demo"


def worker(db, job_id):
    # Protect synchronous callers too. A live job must not be recovered mid-call.
    key = (db, job_id)
    with _lock:
        if key in _claimed:
            return
        _claimed.add(key)
    token = core.request_database.set(db)
    actor = core.request_actor.set(None)
    org = None
    try:
        while True:
            with _changed:
                p = read(db, job_id)
                if p["status"] != "queued":
                    return
                if org is None:
                    org = core.request_organization.set(organization(db, p))
                previous = ("queued", p["attempts"])
                p.update(
                    status="running",
                    attempts=p["attempts"] + 1,
                    error=None,
                    result=None,
                )
                if not write(db, p, previous):
                    return
            retry = False
            try:
                result = execute(p)
                json.dumps(result)
                error = None
            except Exception as exc:  # noqa: BLE001 - sanitize all dependency errors at the worker boundary
                result = None
                error = failure(p, exc)
                retry = p["attempts"] <= min(3, p["max_retries"]) and transient_read(
                    p, exc
                )
            with _changed:
                attempt = p["attempts"]
                p.update(
                    result=result,
                    error=error,
                    status="queued" if retry else ("failed" if error else "completed"),
                )
                # A concurrent cancel wins. Never publish a late result or schedule a stale retry.
                if not write(db, p, ("running", attempt)) or not retry:
                    return
                if _changed.wait_for(
                    lambda: read(db, job_id)["status"] != "queued",
                    timeout=backoff(attempt),
                ):
                    return
    finally:
        if org is not None:
            core.request_organization.reset(org)
        core.request_actor.reset(actor)
        core.request_database.reset(token)
        with _changed:
            _claimed.discard(key)
            _changed.notify_all()


class Scheduler:
    """One active slot per tenant, two total. The executor gets no waiting backlog."""

    def __init__(self, limit=64, per_tenant=8):
        self.limit = limit
        self.per_tenant = per_tenant
        self.ready = OrderedDict()
        self.active = {}
        self.backlog = OrderedDict()
        self.pool = None
        self.closing = False

    def size(self):
        return len(self.active) + sum(len(v) for v in self.ready.values())

    def capacity(self, db):
        return min(
            self.limit - self.size(),
            self.per_tenant - len(self.ready.get(db, ())) - int(db in self.active),
        )

    def admit(self, db):
        if self.closing:
            raise HTTPException(503, "任务池正在关闭", headers={"Retry-After": "2"})
        if db in self.backlog or self.capacity(db) <= 0:
            raise HTTPException(
                429, "任务队列已满，请稍后重试", headers={"Retry-After": "2"}
            )

    def enqueue(self, db, jid):
        self.ready.setdefault(db, deque()).append(jid)

    def refill(self):
        # Historical queues may exceed today's cap. Only materialize available slots.
        for db in list(self.backlog):
            room = self.capacity(db)
            if room <= 0:
                continue
            known = list(self.ready.get(db, ()))
            if db in self.active:
                known.append(self.active[db])
            query = (
                select(jobs.c.id)
                .where(jobs.c.status == "queued", jobs.c.id.not_in(known))
                .limit(room + 1)
            )
            try:
                with db.connect() as c:
                    batch = list(c.execute(query).scalars())
            except SQLAlchemyError:
                # Do not block dispatch for healthy tenants. Leave this backlog on disk.
                logging.getLogger(__name__).warning(
                    "Tenant recovery deferred due to storage failure"
                )
                continue
            self.backlog.pop(db)
            for jid in batch[:room]:
                self.enqueue(db, jid)
            if len(batch) > room:
                self.backlog[db] = True

    def pump(self):
        self.refill()
        while len(self.active) < 2:
            db = next((d for d in self.ready if d not in self.active), None)
            if db is None:
                return
            queue = self.ready.pop(db)
            jid = queue.popleft()
            if queue:
                self.ready[db] = queue
            if self.pool is None:
                self.pool = ThreadPoolExecutor(
                    max_workers=2, thread_name_prefix="finance-job"
                )
            self.active[db] = jid
            try:
                self.pool.submit(self.run, db, jid)
            except RuntimeError:
                self.active.pop(db)
                self.ready.setdefault(db, deque()).appendleft(jid)
                raise

    def run(self, db, jid):
        try:
            worker(db, jid)
        except SQLAlchemyError:
            # Never replay an uncertain commit. A future recovery will reconcile the row.
            logging.getLogger(__name__).error(
                "Job persistence failed, review durable state for %s", jid
            )
        finally:
            with _changed:
                self.active.pop(db)
                _changed.notify_all()
                self.pump()

    def start(self):
        with _lock:
            self.closing = False
            self.pump()

    def shutdown(self):
        with _changed:
            self.closing = True
            _changed.notify_all()
            _changed.wait_for(lambda: not self.active)
            pool, self.pool = self.pool, None
        if pool is not None:
            pool.shutdown(wait=True)


_scheduler = Scheduler()


def submit(kind, body, max_retries=0, dispatch=True):
    if kind not in ("analysis", "report"):
        raise HTTPException(422, "无效任务类型")
    if not 0 <= max_retries <= 3:
        raise HTTPException(422, "重试次数须为0至3")
    if kind == "analysis" and body.get("mode") != "demo":
        raise HTTPException(503, "model_not_configured")
    if "organization_id" in body:
        raise HTTPException(403, "禁止覆盖组织")
    db = core.current_db()
    p = {
        "task_id": core.uid(),
        "kind": kind,
        "input": body,
        "status": "queued",
        "attempts": 0,
        "max_retries": max_retries,
        "organization": core.request_organization.get(),
        "result": None,
        "error": None,
        "created_at": core.now(),
    }
    with _lock:
        if dispatch:
            _scheduler.admit(db)
        jobs.create(db, checkfirst=True)
        with db.begin() as c:
            c.execute(
                jobs.insert().values(
                    id=p["task_id"], status="queued", attempts=0, payload=json.dumps(p)
                )
            )
        if dispatch:
            _scheduler.enqueue(db, p["task_id"])
            _scheduler.pump()
    return p


def cancel(db, job_id):
    with _changed:
        p = read(db, job_id)
        if p["status"] in ("queued", "running"):
            before = (p["status"], p["attempts"])
            if p["status"] == "running":
                p["error"] = {
                    "code": "cancelled_in_flight",
                    "message": "已取消结果发布，已开始的操作可能仍在运行",
                }
            p["status"] = "cancelled"
            if not write(db, p, before):
                return read(db, job_id)
            queue = _scheduler.ready.get(db)
            if queue and job_id in queue:
                queue.remove(job_id)
                if not queue:
                    _scheduler.ready.pop(db)
            _changed.notify_all()
            _scheduler.pump()
        return p


def recover(db, dispatch=True):
    """Fail orphaned running attempts. Return a bounded preview when dispatching."""
    with _lock:
        jobs.create(db, checkfirst=True)
        with db.connect() as c:
            ids = list(
                c.execute(select(jobs.c.id).where(jobs.c.status == "running")).scalars()
            )
        for jid in ids:
            if (db, jid) in _claimed:
                continue
            p = read(db, jid)
            p.update(
                status="failed",
                error={
                    "code": "worker_interrupted",
                    "message": "进程中断，结果未知，需核对后再提交",
                },
            )
            write(db, p, ("running", p["attempts"]))
        query = select(jobs.c.id).where(jobs.c.status == "queued")
        # Startup only needs a preview. Explicit offline inspection retains a full listing.
        if dispatch:
            query = query.limit(_scheduler.per_tenant)
        with db.connect() as c:
            pending = list(c.execute(query).scalars())
        if dispatch and pending:
            _scheduler.backlog[db] = True
            if not _scheduler.closing:
                _scheduler.pump()
        return pending


class JobInput(BaseModel):
    kind: str
    input: dict = Field(default_factory=dict)
    max_retries: int = Field(default=0, ge=0, le=3)


def install(app):
    def startup():
        _scheduler.start()

    async def shutdown():
        from starlette.concurrency import run_in_threadpool

        await run_in_threadpool(_scheduler.shutdown)

    app.router.add_event_handler("startup", startup)
    app.router.add_event_handler("shutdown", shutdown)

    @app.post("/api/v1/jobs", status_code=202)
    def create(body: JobInput):
        try:
            return submit(body.kind, body.input, body.max_retries)
        except HTTPException as exc:
            if exc.headers:
                return JSONResponse(
                    status_code=exc.status_code,
                    headers=exc.headers,
                    content={
                        "error": {
                            "code": str(exc.status_code),
                            "message": str(exc.detail),
                            "trace_id": core.uid(),
                        }
                    },
                )
            raise

    @app.get("/api/v1/jobs/{job_id}")
    def get(job_id: str):
        return read(core.current_db(), job_id)

    @app.post("/api/v1/jobs/{job_id}/cancel")
    def stop(job_id: str):
        return cancel(core.current_db(), job_id)

    @app.get("/api/v1/jobs")
    def listing():
        db = core.current_db()
        with _lock:
            jobs.create(db, checkfirst=True)
            with db.connect() as c:
                records = c.execute(select(jobs.c.payload).limit(200)).scalars()
                return sorted(
                    [json.loads(x) for x in records],
                    key=lambda p: p["created_at"],
                    reverse=True,
                )
