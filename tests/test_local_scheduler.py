"""Local scheduler acceptance. All jobs and users are isolated fixtures."""

import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import app as core
import jobs
import test_agent_memory as memory_fixture
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

ROOT = Path(__file__).resolve().parents[1]


def busy():
    error = sqlite3.OperationalError("sensitive database message")
    error.sqlite_errorcode = sqlite3.SQLITE_BUSY
    return OperationalError("private_sql", {}, error)


class SchedulerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT / "work")
        self.addCleanup(tmp.cleanup)
        self.dbs = [
            core.engine("sqlite:///" + str(Path(tmp.name) / f"{i}.db"))
            for i in range(3)
        ]
        for db in self.dbs:
            self.addCleanup(db.dispose)
        self.db = self.dbs[0]
        self.scheduler = jobs.Scheduler(limit=3, per_tenant=2)
        p = patch.object(jobs, "_scheduler", self.scheduler)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.scheduler.shutdown)
        self.release = threading.Event()
        self.addCleanup(self.release.set)

    def send(self, n=0, **options):
        t = core.request_database.set(self.dbs[n])
        o = core.request_organization.set(f"org{n}")
        try:
            return jobs.submit("report", {}, **options)["task_id"]
        finally:
            core.request_organization.reset(o)
            core.request_database.reset(t)

    def wait(self, condition):
        with jobs._changed:
            self.assertTrue(jobs._changed.wait_for(condition, timeout=10))

    def test_fairness_bound_and_cancel(self):
        seen = []
        started = threading.Event()
        other = threading.Event()

        def execute(p):
            org = core.request_organization.get()
            seen.append(
                (p["task_id"], org, core.current_db() is self.dbs[int(org[-1])])
            )
            (started if org == "org0" else other).set()
            if not self.release.wait(10):
                raise RuntimeError("test barrier")
            return {"ok": True}

        with patch.object(jobs, "execute", side_effect=execute):
            running = self.send()
            self.assertTrue(started.wait(10))
            queued = self.send()
            with self.assertRaises(HTTPException) as limit:
                self.send()
            self.assertEqual(limit.exception.status_code, 429)
            with self.db.connect() as c:
                self.assertEqual(
                    c.scalar(select(func.count()).select_from(jobs.jobs)), 2
                )
            b = self.send(1)
            self.assertTrue(other.wait(10))
            with self.assertRaises(HTTPException) as global_limit:
                self.send(2)
            self.assertEqual(global_limit.exception.status_code, 429)
            self.assertEqual(self.scheduler.size(), 3)
            self.assertEqual(jobs.cancel(self.db, queued)["attempts"], 0)
            self.assertEqual(
                jobs.cancel(self.db, running)["error"]["code"], "cancelled_in_flight"
            )
            self.assertEqual(self.scheduler.size(), 2)
            self.release.set()
            self.wait(lambda: self.scheduler.size() == 0)
        self.assertCountEqual(seen, [(running, "org0", True), (b, "org1", True)])
        self.assertIsNone(jobs.read(self.db, running)["result"])
        self.assertEqual(jobs.read(self.db, running)["status"], "cancelled")
        self.assertEqual(jobs.read(self.db, queued)["status"], "cancelled")
        self.assertEqual(jobs.read(self.dbs[1], b)["status"], "completed")

    def test_recovery_bounded_and_no_live_replay(self):
        pending = [self.send(dispatch=False) for _ in range(9)]
        started = threading.Event()
        seen = []

        def execute(p):
            seen.append(p["task_id"])
            started.set()
            self.release.wait(10)
            return 1

        with patch.object(jobs, "execute", side_effect=execute):
            jobs.recover(self.db)
            self.assertTrue(started.wait(10))
            for _ in range(3):
                jobs.recover(self.db)
                self.assertLessEqual(self.scheduler.size(), 2)
            self.release.set()
            self.wait(lambda: self.scheduler.size() == 0)
        self.assertCountEqual(pending, seen)
        self.assertEqual(jobs.recover(self.db), [])
        for jid in pending:
            self.assertEqual(jobs.read(self.db, jid)["attempts"], 1)

    def test_interrupted_attempt_is_not_safe_to_repeat(self):
        jid = self.send(dispatch=False, max_retries=3)
        p = jobs.read(self.db, jid)
        p.update(status="running", attempts=1)
        jobs.write(self.db, p)
        with patch.object(jobs, "execute") as run:
            self.assertEqual(jobs.recover(self.db), [])
            jobs.worker(self.db, jid)
            run.assert_not_called()
        self.assertEqual(jobs.read(self.db, jid)["error"]["code"], "worker_interrupted")

    def test_transient_only_backoff_and_limit(self):
        jid = self.send(dispatch=False, max_retries=2)
        with (
            patch.object(
                jobs, "execute", side_effect=[busy(), busy(), {"ok": True}]
            ) as run,
            patch.object(jobs.random, "uniform", return_value=0) as jitter,
        ):
            jobs.worker(self.db, jid)
        self.assertEqual(run.call_count, 3)
        self.assertEqual(
            [x.args for x in jitter.call_args_list], [(0.1, 0.2), (0.2, 0.4)]
        )
        self.assertEqual(jobs.read(self.db, jid)["status"], "completed")
        jid = self.send(dispatch=False, max_retries=3)
        with (
            patch.object(jobs, "execute", side_effect=busy()),
            patch.object(jobs, "backoff", return_value=0),
        ):
            jobs.worker(self.db, jid)
        p = jobs.read(self.db, jid)
        self.assertEqual((p["attempts"], p["status"]), (4, "failed"))
        self.assertNotIn("sensitive", str(p))
        self.assertNotIn("private_sql", str(p))

    def test_cancel_interrupts_backoff(self):
        retry = threading.Event()

        def delay(_):
            retry.set()
            return 60

        with (
            patch.object(jobs, "execute", side_effect=busy()) as run,
            patch.object(jobs, "backoff", side_effect=delay),
        ):
            jid = self.send(max_retries=3)
            self.assertTrue(retry.wait(10))
            jobs.cancel(self.db, jid)
            self.wait(lambda: self.scheduler.size() == 0)
            self.assertEqual(run.call_count, 1)
        self.assertEqual(jobs.read(self.db, jid)["status"], "cancelled")

    def test_unknown_or_permanent_result_no_retry(self):
        for exc in [
            TimeoutError(),
            HTTPException(504),
            HTTPException(503),
            ValueError(),
            sqlite3.OperationalError("database is locked"),
        ]:
            jid = self.send(dispatch=False, max_retries=3)
            with patch.object(jobs, "execute", side_effect=exc) as run:
                jobs.worker(self.db, jid)
            self.assertEqual(run.call_count, 1)
            self.assertEqual(jobs.read(self.db, jid)["status"], "failed")

    def test_analysis_partial_write_no_replay(self):
        token = core.request_database.set(self.db)
        try:
            for error in (busy(), TimeoutError()):
                p = jobs.submit("analysis", {"mode": "demo"}, 3, dispatch=False)

                def partial(_body, ex=error):
                    core.save_task(
                        {"task_id": core.uid(), "type": "analysis", "fixture": True}
                    )
                    raise ex

                with patch("integrations.execute_analysis", side_effect=partial) as run:
                    jobs.worker(self.db, p["task_id"])
                    jobs.recover(self.db)
                    self.assertEqual(run.call_count, 1)
                result = jobs.read(self.db, p["task_id"])
                self.assertIn(
                    result["error"]["code"], ("timeout_unknown", "outcome_unknown")
                )
            with self.db.connect() as c:
                self.assertEqual(
                    c.scalar(select(func.count()).select_from(core.tasks)), 2
                )
        finally:
            core.request_database.reset(token)

    def test_drain_reject_and_reopen(self):
        started = threading.Event()

        def block(_):
            started.set()
            self.release.wait(10)
            return 1

        with patch.object(jobs, "execute", side_effect=block):
            a = self.send()
            self.assertTrue(started.wait(10))
            b = self.send()
            t = threading.Thread(target=self.scheduler.shutdown)
            t.start()
            self.wait(lambda: self.scheduler.closing)
            with self.assertRaises(HTTPException) as e:
                self.send()
            self.assertEqual(e.exception.status_code, 503)
            self.release.set()
            t.join(10)
            self.assertFalse(t.is_alive())
        for jid in (a, b):
            self.assertEqual(jobs.read(self.db, jid)["status"], "completed")
        self.assertIsNone(self.scheduler.pool)
        app = FastAPI()
        jobs.install(app)
        with TestClient(app):
            self.assertFalse(self.scheduler.closing)
            jid = self.send()
        self.assertTrue(self.scheduler.closing)
        self.assertIsNone(self.scheduler.pool)
        self.assertEqual(jobs.read(self.db, jid)["status"], "completed")

    def test_real_http_authority_and_backpressure(self):
        fixture = memory_fixture.AgentMemoryTest()
        fixture.setUp()
        started = threading.Event()

        def block(_):
            started.set()
            self.release.wait(10)
            return {"org": core.request_organization.get()}

        try:
            client = fixture.client
            url = "/api/v1/jobs"
            with patch.object(jobs, "execute", side_effect=block):
                p = client.post(url, json={"kind": "report"})
                self.assertEqual(p.status_code, 202)
                self.assertTrue(started.wait(10))
                self.assertEqual(
                    client.post(url, json={"kind": "report"}).status_code, 202
                )
                full = client.post(url, json={"kind": "report"})
                self.assertEqual(full.status_code, 429)
                self.assertEqual(full.headers["Retry-After"], "2")
                fixture.login("visitor")
                self.assertEqual(
                    client.get(url + "/" + p.json()["task_id"]).status_code, 404
                )
                self.assertEqual(
                    client.post(url, json={"kind": "report"}).status_code, 202
                )
                fixture.login("viewer")
                self.assertEqual(
                    client.post(url, json={"kind": "report"}).status_code, 403
                )
                self.release.set()
                self.wait(lambda: self.scheduler.size() == 0)
        finally:
            self.release.set()
            self.scheduler.shutdown()
            fixture.tearDown()

    def test_full_default_capacity_no_duplicate_persistence(self):
        root = Path(self.db.url.database).parent
        for i in range(3, 9):
            db = core.engine("sqlite:///" + str(root / f"{i}.db"))
            self.dbs.append(db)
            self.addCleanup(db.dispose)
        scheduler = jobs.Scheduler()
        gate = threading.Barrier(3)
        executed = []

        def controlled(p):
            executed.append(p["task_id"])
            if not self.release.is_set():
                gate.wait(20)
                self.release.wait(20)
            return "ok"

        with (
            patch.object(jobs, "_scheduler", scheduler),
            patch.object(jobs, "execute", side_effect=controlled),
        ):
            try:
                accepted = [self.send(org) for org in range(8) for _ in range(8)]
                gate.wait(20)
                self.assertEqual((scheduler.size(), len(scheduler.active)), (64, 2))
                with self.assertRaises(HTTPException) as full:
                    self.send(8)
                self.assertEqual(full.exception.status_code, 429)
                self.assertEqual(len(executed), 2)
            finally:
                self.release.set()
                scheduler.shutdown()
            self.assertCountEqual(executed, accepted)
            self.assertEqual(scheduler.size(), 0)
            for db in self.dbs[:8]:
                with db.connect() as c:
                    self.assertEqual(
                        c.scalar(
                            select(func.count())
                            .select_from(jobs.jobs)
                            .where(jobs.jobs.c.status == "completed")
                        ),
                        8,
                    )

    def test_real_sqlite_busy_in_read_dependency(self):
        from contextlib import closing

        path = Path(self.db.url.database).parent / "read_source.sqlite"
        with (
            closing(sqlite3.connect(path, timeout=0)) as writer,
            closing(sqlite3.connect(path, timeout=0)) as reader,
        ):
            writer.execute("CREATE TABLE evidence (id INTEGER)")
            writer.commit()
            writer.execute("BEGIN EXCLUSIVE")

            def query(_):
                return reader.execute("SELECT COUNT(*) FROM evidence").fetchone()[0]

            def release_lock(_):
                writer.rollback()
                return 0

            jid = self.send(dispatch=False, max_retries=1)
            with (
                patch.object(jobs, "execute", side_effect=query),
                patch.object(jobs, "backoff", side_effect=release_lock),
            ):
                jobs.worker(self.db, jid)
            p = jobs.read(self.db, jid)
            self.assertEqual(
                (p["attempts"], p["status"], p["result"]), (2, "completed", 0)
            )

    def test_late_write_after_cancel_cannot_overwrite(self):
        jid = self.send(dispatch=False)
        stale = jobs.read(self.db, jid)
        jobs.cancel(self.db, jid)
        stale.update(status="running", attempts=1)
        self.assertFalse(jobs.write(self.db, stale, ("queued", 0)))
        self.assertEqual(jobs.read(self.db, jid)["status"], "cancelled")

    def test_interrupted_child_after_effect(self):
        import subprocess
        import sys
        from textwrap import dedent
        from uuid import uuid4

        dbfile = Path(self.db.url.database).parent / "child.sqlite"
        interrupted, waiting = str(uuid4()), str(uuid4())
        child = dedent("""
            import sys
            import app as core
            import jobs
            from unittest.mock import patch
            db=core.engine("sqlite:///"+sys.argv[1])
            core.request_database.set(db)
            with patch.object(core,"uid",side_effect=sys.argv[2:4]):
                p=jobs.submit("analysis",{"mode":"demo"},3,dispatch=False)
                jobs.submit("report",{},dispatch=False)
            def partial(task):
                core.save_task({"task_id":"one-effect","type":"analysis","fixture":True})
                raise SystemExit(17)
            try:
                with patch.object(jobs,"execute",side_effect=partial):
                    jobs.worker(db,p["task_id"])
            finally:
                db.dispose()
        """)
        result = subprocess.run(
            [sys.executable, "-B", "-c", child, str(dbfile), interrupted, waiting],
            check=False,  # Intentional SystemExit(17) in the isolated child.
            capture_output=True,
            timeout=30,
            cwd=ROOT,
        )
        self.assertEqual(result.returncode, 17, result.stderr)
        db = core.engine("sqlite:///" + str(dbfile))
        self.addCleanup(db.dispose)
        self.assertEqual(jobs.read(db, interrupted)["status"], "running")
        with patch.object(jobs, "execute", wraps=jobs.execute) as invoked:
            jobs.recover(db)
            self.wait(lambda: self.scheduler.size() == 0)
            jobs.recover(db)
            self.assertEqual(
                [c.args[0]["task_id"] for c in invoked.call_args_list], [waiting]
            )
        self.assertEqual(jobs.read(db, waiting)["status"], "completed")
        self.assertEqual(
            jobs.read(db, interrupted)["error"]["code"], "worker_interrupted"
        )
        with db.connect() as c:
            self.assertEqual(c.scalar(select(func.count()).select_from(core.tasks)), 1)
