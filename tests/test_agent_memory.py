"""Offline acceptance through actual FastAPI routes and session middleware."""

import hashlib
import io
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend"), str(ROOT)]
import app as core
import identity
from agent_memory import encode
from fastapi.testclient import TestClient
from knowledge_vectors import effective_documents

ROUTE = "/api/v1/analysis/memory/turn"


class AgentMemoryTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / "work")
        self.base = Path(self.temp.name)
        self.env = patch.dict(os.environ, FINAGENT_AUTH_MODE="users")
        self.env.start()
        self.previous = getattr(core.app.state, "db", None)
        self.previous_root = getattr(core.app.state, "tenant_root", None)
        core.app.state.db = core.engine(
            "sqlite:///" + str(self.base / "control.sqlite")
        )
        core.app.state.tenant_root = self.base / "tenants"
        self.client = TestClient(core.app)
        a = identity.create_org("A")["id"]
        b = identity.create_org("B")["id"]
        for name, org, role in (
            ("author", a, "org_admin"),
            ("peer", a, "analyst"),
            ("visitor", b, "org_admin"),
            ("viewer", a, "reader"),
        ):
            identity.create_user(name, "Local-fixture-123", org, role)
        self.login("author")

    def tearDown(self):
        self.client.close()
        for key, engine in list(identity.engines.items()):
            if key.startswith(str(self.base)):
                engine.dispose()
                identity.engines.pop(key)
        core.app.state.db.dispose()
        if self.previous is None:
            del core.app.state.db
        else:
            core.app.state.db = self.previous
        if self.previous_root is None:
            del core.app.state.tenant_root
        else:
            core.app.state.tenant_root = self.previous_root
        self.env.stop()
        self.temp.cleanup()

    def login(self, name):
        response = self.client.post(
            "/api/v1/auth/login",
            json={"username": name, "password": "Local-fixture-123"},
        )
        self.assertEqual(response.status_code, 200, response.text)

    def turn(self, rid, question, expected=200, **kwargs):
        body = {
            "project": "paper",
            "session": "s1",
            "request_id": str(rid),
            "question": question,
        }
        body.update(kwargs)
        response = self.client.post(ROUTE, json=body)
        self.assertEqual(response.status_code, expected, response.text)
        return response.json()

    def doc(self, title, text, version="1", effective="2021-01-01"):
        r = self.client.post(
            "/api/v1/knowledge/documents",
            json={
                "title": title,
                "text": text,
                "version": version,
                "effective_date": effective,
                "locator": "第1页",
            },
        )
        self.assertEqual(r.status_code, 201, r.text)
        return r.json()

    def test_reorder_replay_stale(self):
        q = "论文引用及来源核验"
        self.doc("A", q + "规范甲")
        self.doc("B", q + "规范乙")
        result = self.turn("query", q)
        self.assertEqual(len(result["candidates"]), 2)
        ref = result["candidates"][1]
        self.doc("C", q)
        self.assertEqual(self.turn("pick", "刚才第二篇")["reference"], ref)
        self.assertNotEqual(self.turn("new", q, session="other")["candidates"][1], ref)
        opts = {"tool": "save", "position": 2, "alias": "规范"}
        saved = self.turn("save", "收藏第二篇", **opts)
        retry = self.turn("save", "收藏第二篇", **opts)
        self.assertTrue(retry["replay"])
        self.assertEqual(retry["sequence"], saved["sequence"])
        self.turn("save", "改写", expected=409, **opts)
        read = {"tool": "recall", "alias": "规范", "session": "other"}
        self.assertEqual(self.turn("read", "展开", **read)["reference"], ref)
        self.doc(ref["title"], "新版规范不沿用旧口径", "2", "2022-01-01")
        for rid in ("read", "again"):
            stale = self.turn(rid, "展开", **read)
            self.assertEqual(stale["status"], "stale_source")
            self.assertNotIn("excerpt", stale)
        self.assertEqual(self.turn("query", q)["availability"][1], "stale_source")
        self.assertEqual(
            self.turn("forget", "删除", tool="forget", alias="规范")["removed"], 1
        )
        self.assertEqual(self.turn("x", "展开", **read)["status"], "clarify")

    def test_identity_and_isolation(self):
        self.doc("A", "论文引文")
        self.turn("1", "论文引文")
        self.turn("2", "保存", tool="save", alias="专题", position=1)
        for kwargs in ({"project": "elsewhere"}, {"session": "other"}):
            self.assertEqual(self.turn("r", "第一篇", **kwargs)["status"], "clarify")
        self.assertEqual(
            self.turn("r2", "读取", project="elsewhere", tool="recall", alias="专题")[
                "status"
            ],
            "clarify",
        )
        self.turn("h", "test", organization="A", expected=422)
        self.turn("x", "付款", tool="payment", expected=422)
        for name in ("peer", "visitor"):
            self.login(name)
            self.assertEqual(self.turn("1", "我最初问了什么")["status"], "clarify")
            self.assertEqual(
                self.turn("2", "读取", tool="recall", alias="专题")["status"], "clarify"
            )
        self.login("viewer")
        self.turn("1", "test", expected=403)
        self.client.post("/api/v1/auth/logout")
        self.turn("1", "test", expected=401)

    def test_budget_tools_and_original(self):
        q = "仅限2022年后，暂时考虑增加样本。" + "研究资料" * 50
        self.turn(1, q)
        for i in range(2, 33):
            self.turn(i, q + str(i))
        result = self.turn(33, "总结对话", budget_bytes=512)
        self.assertLessEqual(len(encode(result["index"]).encode()), 512)
        self.assertEqual(result["index"][-1]["sequence"], 32)
        self.assertTrue(result["index"][0]["truncated"])
        self.assertEqual(result["older_range"], [1, result["first_available"] - 1])
        self.assertEqual(self.turn(34, "我最初问了什么？")["original"]["question"], q)
        for i in range(1, 33):
            row = self.turn("fetch-" + str(i), "原文", tool="original", position=i)
            self.assertEqual(row["original"]["question"], q if i == 1 else q + str(i))
        self.assertEqual(self.turn(80, "保存这篇")["status"], "clarify")
        self.assertEqual(
            self.turn(81, "错误", tool="feedback", position=1, feedback="incorrect")[
                "target_tool"
            ],
            "search",
        )
        print(
            "32 messages, raw question bytes",
            sum(len((q if i == 1 else q + str(i)).encode()) for i in range(1, 33)),
            "index bytes",
            result["index_bytes"],
        )

    def test_concurrent_retry_and_preference(self):
        self.doc("A", "论文引用规则一")
        self.doc("B", "论文引用规则二")

        def request(_):
            return self.turn("same", "设置偏好", tool="preference", limit=1)

        with ThreadPoolExecutor(max_workers=6) as pool:
            rows = list(pool.map(request, range(12)))
        self.assertEqual(sum(not row["replay"] for row in rows), 1)
        self.assertEqual({r["sequence"] for r in rows}, {1})
        self.assertEqual(
            len(self.turn("n", "论文引用规则", session="s2")["candidates"]), 1
        )
        self.assertEqual(
            len(self.turn("n", "论文引用规则", project="p2")["candidates"]), 2
        )

    def test_effective_and_historical(self):
        q = "引用规范原文页码必须记录"
        self.doc("引用规范", q)
        self.doc("引用规范", "文献应登记永久链接和段落位置", "2", "2022-01-01")
        self.doc("引用规范", "新资料", "3", "2099-01-01")

        def versions(**params):
            r = self.client.get("/api/v1/knowledge/vector-search", params=params)
            return [d["version"] for d in r.json()["matches"]]

        self.assertNotIn("1", versions(q=q))
        self.assertEqual(versions(q="文献应登记永久链接和段落位置"), ["2"])
        self.assertEqual(versions(q=q, as_of="2021-12-01"), ["1"])
        self.assertEqual(versions(q=q, version="1"), ["1"])
        self.assertEqual(
            len(
                effective_documents(
                    [{"title": "A", "version": "2", "effective_date": "2022-01-01"}] * 2
                )
            ),
            2,
        )
        self.doc("引用规范", q, "4", "2022-01-01")
        self.turn("query", q)
        self.assertEqual(self.turn("pick", "第一篇")["status"], "ambiguous_version")

    def test_tool_routing_feedback_and_focus(self):
        catalog = self.client.get("/api/v1/analysis/memory/tools").json()
        self.assertEqual(len(catalog["tools"]), 10)
        self.assertEqual(
            {t["name"] for t in catalog["tools"] if t["explicit"]},
            {"save", "feedback", "forget", "preference"},
        )
        for i, q in enumerate(["这篇", "保存第二篇", "删除第一篇", "第二篇和第三篇"]):
            self.assertEqual(self.turn(i, q)["status"], "clarify")
        self.doc("甲", "论文引文规范一")
        self.doc("乙", "论文引文规范二")
        search = self.turn(5, "论文引文规范")
        self.assertEqual(self.turn(6, "这篇")["status"], "clarify")
        selected = self.turn(7, "第二篇")
        self.assertEqual(
            self.turn(8, "展开这篇的原文")["reference"], selected["reference"]
        )
        args = {"tool": "feedback", "position": search["sequence"]}
        self.turn(9, "不适用", feedback="incorrect", **args)
        self.assertEqual(self.turn(10, "第一篇")["status"], "clarify")
        self.assertEqual(self.turn(11, "复盘反馈")["recheck"], [search["sequence"]])
        self.assertEqual(self.turn(12, "复盘反馈", session="s2")["reviews"], [])
        self.turn(13, "已核对", feedback="useful", **args)
        self.assertEqual(self.turn(14, "复盘反馈")["recheck"], [])
        self.assertEqual(self.turn(15, "第二篇")["reference"], selected["reference"])
        self.turn(16, "误写", tool="search", alias="示例", expected=422)

    def test_source_round_trip(self):
        buf = io.BytesIO()
        text = "论文证据回查规范"
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(
                "word/document.xml",
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>'
                + text
                + "</w:t></w:r></w:p></w:body></w:document>",
            )
        raw = buf.getvalue()
        response = self.client.post(
            "/api/v1/knowledge/upload",
            data={"title": "模拟文献", "version": "1", "effective_date": "2022-01-01"},
            files={"file": ("paper.docx", raw)},
        )
        self.assertEqual(response.status_code, 201, response.text)
        self.turn("1", text)
        selected = self.turn("2", "这篇")
        self.assertEqual(selected["excerpt"], text)
        ref = selected["reference"]
        self.assertIn("DOCX paragraph 1", ref["locator"])
        self.assertEqual(
            ref["content_sha256"], hashlib.sha256(text.encode()).hexdigest()
        )
        path = "/api/v1/knowledge/sources/" + ref["source_id"]
        restored = self.client.get(path)
        self.assertEqual(restored.content, raw)
        self.assertEqual(hashlib.sha256(raw).hexdigest(), ref["source_sha256"])
        self.login("visitor")
        self.assertEqual(self.client.get(path).status_code, 404)

    @unittest.skipUnless(
        shutil.which("node"), "Node.js is required for client acceptance"
    )
    def test_node_client_over_loopback(self):
        import uvicorn

        self.doc("引用", "论文证据回查规范")
        self.doc("图像", "图像识别方法")
        config = uvicorn.Config(
            core.app, lifespan="off", log_level="error", access_log=False
        )
        server = uvicorn.Server(config)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
            worker = threading.Thread(
                target=server.run, kwargs={"sockets": [sock]}, daemon=True
            )
            worker.start()
            try:
                deadline = time.monotonic() + 10
                while (
                    not server.started
                    and worker.is_alive()
                    and time.monotonic() < deadline
                ):
                    time.sleep(0.01)
                self.assertTrue(server.started)
                env = {
                    k: os.environ[k]
                    for k in ("PATH", "SystemRoot", "TEMP", "TMP")
                    if k in os.environ
                }
                env["TEST_MEMORY_SESSION"] = self.client.cookies["finagent_session"]
                subprocess.run(
                    [
                        shutil.which("node"),
                        str(ROOT / "tests" / "agent_memory_client.mjs"),
                        origin,
                    ],
                    check=True,
                    timeout=25,
                    env=env,
                )
            finally:
                server.should_exit = True
                worker.join(10)
                self.assertFalse(worker.is_alive())

    @unittest.skipUnless(
        os.environ.get("MEMORY_TEST_MINILM") == "1",
        "requires pre-provisioned local MiniLM",
    )
    def test_real_retrieval_versions(self):
        import semantic_routes

        from agents.semantic import Semantic

        old = "论文引用规范需要注明原文页码"
        new = "论文引用规范需要注明出处和链接"
        self.doc("模拟引用规范", old)
        self.doc("模拟引用规范", new, "2", "2022-01-01")
        self.doc("模拟引用规范", old, "3", "2099-01-01")
        engine = Semantic()
        self.assertEqual(engine.initialize()["status"], "ready")
        with patch.object(semantic_routes, "engine", engine):
            for route in ["vector-search", "semantic-search", "hybrid-search"]:
                for params, expected in [
                    ({"q": new}, "2"),
                    ({"q": old, "as_of": "2021-12-31"}, "1"),
                    ({"q": old, "version": "1"}, "1"),
                ]:
                    with self.subTest(route=route, params=params):
                        res = self.client.get(
                            "/api/v1/knowledge/" + route, params=params
                        )
                        self.assertEqual(res.status_code, 200, res.text)
                        self.assertEqual(
                            {d["version"] for d in res.json()["matches"]}, {expected}
                        )
                        if route == "hybrid-search":
                            self.assertTrue(res.json()["citation_validation"]["valid"])
