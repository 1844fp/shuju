"""G01 local acceptance with temporary authenticated tenants, no model or external services."""

import io
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import knowledge_governance as gov
import semantic_routes
import test_agent_memory as fixture

PREFIX = "/api/v1/governance/"
TEXT = "项目甲专属文献核对方法"


def ref(rid="doc", version="1", kind="rag", pid="p1"):
    return {"resource_id": rid, "project_id": pid, "version": version, "kind": kind}


class Governance(unittest.TestCase):
    def setUp(self):
        self.f = fixture.AgentMemoryTest()
        self.f.setUp()
        self.addCleanup(self.f.tearDown)
        self.client = self.f.client
        self.login = self.f.login
        self.turn = self.f.turn
        self.org = self.client.get("/api/v1/auth/me").json()["organization_id"]
        reviewer = fixture.identity.create_user(
            "reviewer", "Local-fixture-123", self.org, "org_admin"
        )
        self.reviewer = reviewer["id"]
        self.project("p1")

    def project(self, pid):
        self.call("projects", {"project_id": pid, "reviewer_id": self.reviewer}, 201)

    def call(self, endpoint, data, status=200):
        res = self.client.post(PREFIX + endpoint, json=data)
        self.assertEqual(res.status_code, status, res.text[:200])
        return res.json()

    def check(self, key, allowed):
        out = self.call("check", key)
        self.assertEqual(set(out), set(key) | {"allowed", "reason"})
        self.assertIs(out["allowed"], allowed, out)
        self.assertNotIn(TEXT, str(out))
        return out["reason"]

    def add(self, key, category="source", parents=(), status=201):
        links = [
            {k: v for k, v in item.items() if k != "project_id"} for item in parents
        ]
        return self.call(
            "resources",
            {
                **key,
                "title": key["resource_id"],
                "text": TEXT + category,
                "locator": "第3段",
                "category": category,
                "parents": links,
            },
            status,
        )

    def decide(self, key, action="approve", status=200):
        self.login("reviewer")
        try:
            return self.call("transition", {**key, "action": action}, status)
        finally:
            self.login("author")

    def search(self, project=None, route="vector-search"):
        params = {"q": TEXT}
        if project is not None:
            params["project_id"] = project
        res = self.client.get("/api/v1/knowledge/" + route, params=params)
        self.assertEqual(res.status_code, 200, res.text)
        return res.json()["matches"]

    def test_chain_and_revocation(self):
        keys = [ref(), ref("piece"), ref("summary"), ref("note", kind="memory")]
        for i, (key, cat) in enumerate(
            zip(keys, ["source", "knowledge", "summary", "memory"])
        ):
            self.add(key, cat, keys[i - 1 : i] if i else ())
            self.check(key, False)
            self.decide(key)
            self.check(key, True)
        self.assertIn(TEXT, str(self.call("read", keys[-1])))
        self.assertEqual(len(self.search("p1")), 3)
        self.assertEqual(self.search(), [])
        self.call("transition", {**keys[0], "action": "revoke"})
        for item in keys:
            self.check(item, False)
            self.call("read", item, 404)
        self.assertEqual(self.search("p1"), [])
        self.decide(keys[0], "approve", 409)

    def test_authority(self):
        key = ref()
        self.add(key)
        self.call("transition", {**key, "action": "approve"}, 403)
        self.call("review", key, 403)
        self.login("reviewer")
        self.assertIn(TEXT, str(self.call("review", key)))
        self.call("transition", {**key, "action": "approve"})
        self.check(key, False)
        self.login("author")
        self.project("p2")
        self.check(ref(pid="p2"), False)
        self.add(ref("other", pid="p2"), "summary", [key], 409)
        self.check(ref(version="different"), False)
        self.check(ref(kind="memory"), False)
        for field in ("org", "organization_id", "owner", "text", "actor"):
            self.call("check", {**key, field: "x"}, 422)
        for field, value in (
            ("project_id", "x" * 129),
            ("version", 1),
            ("resource_id", " x"),
            ("kind", "bad"),
        ):
            self.call("check", {**key, field: value}, 422)
        for user in ("peer", "visitor"):
            self.login(user)
            self.check(key, False)
            self.assertEqual(self.search("p1"), [])
            self.call("read", key, 404)
            self.call("transition", {**key, "action": "revoke"}, 403)
        self.login("viewer")
        self.call("check", key, 403)
        self.client.post("/api/v1/auth/logout")
        self.call("check", key, 401)

    def test_quarantine_and_version(self):
        src = ref()
        self.add(src)
        self.decide(src)
        self.add(src, status=409)
        child = ref("child")
        self.add(child, "summary", [src])
        new = ref(version="2")
        self.add(new)
        self.check(src, True)
        self.decide(new)
        self.assertEqual(self.check(src, False), "superseded")
        self.decide(child, status=409)
        self.check(new, True)
        self.decide(new, "quarantine")
        self.assertEqual(self.check(new, False), "quarantined")
        self.check(src, False)
        self.decide(new, status=409)
        self.assertEqual(self.search("p1"), [])

    def test_original_and_replay(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(
                "word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>'
                + TEXT
                + "</w:t></w:r></w:p></w:body></w:document>",
            )
        raw = buf.getvalue()
        result = self.client.post(
            "/api/v1/knowledge/upload",
            data={
                "title": "文献",
                "version": "1",
                "effective_date": "2022-01-01",
                "project_id": "p1",
                "resource_id": "doc",
            },
            files={"file": ("paper.docx", raw)},
        )
        self.assertEqual(result.status_code, 201, result.text)
        path = "/api/v1/knowledge/sources/" + result.json()["source_id"]
        self.assertEqual(self.client.get(path + "?project_id=p1").status_code, 404)
        self.decide(ref())
        self.assertEqual(self.client.get(path + "?project_id=p1").content, raw)
        self.assertEqual(self.client.get(path).status_code, 404)
        self.assertEqual(self.client.get(path + "?project_id=p2").status_code, 404)

        def turn(r, q, **args):
            return self.turn(r, q, project="p1", **args)

        self.assertEqual(len(turn(1, TEXT)["candidates"]), 1)
        self.assertEqual(turn(2, "这篇")["excerpt"], TEXT)
        saved = turn(3, "收藏", tool="save", alias="规范", position=1)
        key = saved["memory"]
        self.check(key, False)
        self.assertNotIn("excerpt", turn(4, "读取", tool="recall", alias="规范"))
        self.decide(key)
        self.assertEqual(turn(5, "读取", tool="recall", alias="规范")["excerpt"], TEXT)
        self.call("transition", {**ref(), "action": "revoke"})
        self.check(key, False)
        self.assertEqual(self.client.get(path + "?project_id=p1").status_code, 404)
        self.assertNotIn("excerpt", turn(5, "读取", tool="recall", alias="规范"))
        self.assertNotIn("excerpt", turn(6, "读取", tool="recall", alias="规范"))
        self.assertNotIn("excerpt", turn(2, "这篇"))
        self.assertEqual(turn(1, TEXT)["candidates"], [{"status": "stale_source"}])

    def test_index_and_tamper(self):
        response = self.client.post(
            "/api/v1/knowledge/documents",
            json={
                "project_id": "p1",
                "resource_id": "doc",
                "title": "甲",
                "text": TEXT,
                "locator": "第1页",
                "version": "1",
                "effective_date": "2020-01-01",
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(self.search("p1"), [])
        self.decide(ref())

        class Stub:
            status = "ready"

            def __init__(self):
                self.provenance = {"revision": "local-stub"}

            def info(self):
                return {}

            def search(self, q, items, *args):
                return items

        with patch.object(semantic_routes, "engine", Stub()):
            for route in ("vector-search", "semantic-search", "hybrid-search"):
                self.assertEqual(len(self.search("p1", route)), 1)
                self.assertEqual(self.search("p2", route), [])
                self.assertEqual(self.search(None, route), [])
        db = fixture.identity.tenant_engine(self.org)
        with db.begin() as c:
            c.execute(gov.resources.update().values(payload="{}"))
        self.assertEqual(self.check(ref(), False), "integrity")
        self.assertEqual(self.search("p1"), [])

    def test_concurrent_duplicate(self):
        body = {
            **ref(),
            "category": "source",
            "title": "A",
            "locator": "p1",
            "text": "data",
        }

        def create(_):
            return self.client.post(PREFIX + "resources", json=body).status_code

        with ThreadPoolExecutor(4) as pool:
            codes = list(pool.map(create, range(8)))
        self.assertEqual(sorted(codes), [201] + [409] * 7)

    def test_forget(self):
        self.add(ref())
        self.decide(ref())
        self.turn(1, TEXT, project="p1")
        k = self.turn(2, "保存", tool="save", project="p1", alias="X", position=1)[
            "memory"
        ]
        self.decide(k)
        self.check(k, True)
        self.turn(3, "忘记", tool="forget", alias="X", project="p1")
        self.check(k, False)
        self.check(ref(), True)

    def test_multiple_parents_and_no_revival(self):
        a, b = ref("A"), ref("B")
        for item in (a, b):
            self.add(item)
            self.decide(item)
        note = ref("note", kind="memory")
        self.add(note, "memory", [a, b])
        self.decide(note)
        self.check(note, True)
        self.add(ref("back"), "summary", [note], 422)
        self.add(ref("self"), "knowledge", [], 422)
        self.add(ref("dupe"), "summary", [a, a], 422)
        new = ref("B", "2")
        self.add(new)
        self.decide(new)
        self.check(a, True)
        self.check(new, True)
        self.assertEqual(self.check(note, False), "dependency_invalid")
        self.call("read", note, 404)
        self.decide(new, "quarantine")
        self.check(note, False)
        self.check(b, False)

    def test_analyst_identity_and_no_demo(self):
        self.login("peer")
        self.project("p3")
        doc = ref(pid="p3")
        self.add(doc)
        self.call("transition", {**doc, "action": "approve"}, 403)
        self.decide(doc)
        self.check(doc, False)
        self.login("peer")
        self.check(doc, True)
        self.call("transition", {**doc, "action": "revoke"})
        self.check(doc, False)
        import os

        with patch.dict(os.environ, FINAGENT_AUTH_MODE="demo"):
            self.call("check", doc, 401)

    def test_concurrent_revoke_and_approve(self):
        root = ref()
        self.add(root)
        self.decide(root)
        child = ref("derived")
        self.add(child, "summary", [root])
        self.login("reviewer")

        def attempt(pair):
            k, action = pair
            return self.client.post(
                PREFIX + "transition", json={**k, "action": action}
            ).status_code

        with ThreadPoolExecutor(2) as pool:
            status = list(pool.map(attempt, [(root, "revoke"), (child, "approve")]))
        self.assertEqual(status[0], 200)
        self.assertIn(status[1], (200, 409))
        self.login("author")
        self.check(root, False)
        self.check(child, False)
        self.assertEqual(self.search("p1"), [])

    def test_revoke_during_search(self):
        import threading

        import knowledge_vectors

        self.add(ref())
        self.decide(ref())
        entered = threading.Event()
        proceed = threading.Event()
        rank = knowledge_vectors.rank_documents

        def pause(*args, **kwargs):
            matches = rank(*args, **kwargs)
            self.assertTrue(matches)
            entered.set()
            self.assertTrue(proceed.wait(10))
            return matches

        with (
            patch.object(knowledge_vectors, "rank_documents", side_effect=pause),
            ThreadPoolExecutor(1) as executor,
        ):
            pending = executor.submit(self.search, "p1")
            try:
                self.assertTrue(entered.wait(10))
                self.call("transition", {**ref(), "action": "revoke"})
            finally:
                proceed.set()
            self.assertEqual(pending.result(timeout=10), [])

    def test_evidence_and_scope_must_be_explicit(self):
        me = self.client.get("/api/v1/auth/me").json()["id"]
        self.call("projects", {"project_id": "self", "reviewer_id": me}, 422)
        future = {
            **ref(),
            "category": "source",
            "effective_date": "2099-01-01",
            "text": TEXT,
            "title": "未来版本",
            "locator": "p2",
        }
        self.call("resources", future, 201)
        self.decide(ref(), status=409)
        self.check(ref(), False)
        self.assertEqual(self.search("p1"), [])
        self.call(
            "resources",
            {
                **ref("x"),
                "text": TEXT,
                "title": "无来源",
                "locator": "p2",
                "category": "summary",
            },
            422,
        )
