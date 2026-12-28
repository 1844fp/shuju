import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from infrastructure import ai_delivery as delivery, ai_subscription as sub
from infrastructure.ai_data import ROOT, publish

QA = dict(id="a", kind="evaluation", source="test", prompt="one", answer="1",
          split="test", rights="synthetic", rubric="exact")
DOC = dict(id="b", kind="evidence", source="test", text="hello", locator="p1",
           rights="licensed")


class DeliveryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT/"work")
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.path = self.base/"catalog.sqlite"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)

    def test_trace_diff_and_retirement(self):
        x = publish(self.db, ["", json.dumps(QA), json.dumps(QA), json.dumps(DOC)])
        y = publish(self.db, [json.dumps(dict(QA, answer="2"))])
        catalog = delivery.Catalog(self.path)
        self.assertEqual(catalog.trace(x, "evaluation", "a")["line"], 2)
        self.assertEqual(catalog.history()[0]["quality"]["duplicate_rows"], 1)
        self.assertEqual(catalog.diff(x, y), {"removed":[["evidence","b"]],
                                              "changed":[["evaluation","a"]], "added":[]})
        self.assertEqual(catalog.history()[-1]["parent"], x)
        self.assertNotIn("answer", catalog.trace(x, "evaluation", "a"))
        self.assertEqual(catalog.restore(self.db, x), x)
        self.assertEqual(catalog.history()[-1]["parent"], y)
        delivery.retire(self.db, y, "superseded")
        with self.assertRaisesRegex(ValueError, "retired"):
            catalog.restore(self.db, y)
        with self.assertRaisesRegex(ValueError, "retired"):
            publish(self.db, [json.dumps(dict(QA, answer="2"))])

    def test_crash_and_supersession(self):
        actions = {"writing":{"b":"v1"}, "evaluation":[]}
        delivery.stage(self.db, "v", actions)
        delivery.stage(self.db, "v", actions)
        first = delivery.status(self.db)
        self.assertEqual(len(first), 2)
        delivery.stage(self.db, "v", dict(actions, writing={}))
        old = first["writing"]["id"]
        self.assertEqual(self.db.execute("SELECT state FROM ai_delivery WHERE id=?", (old,)).fetchone()[0],
                         "superseded")
        self.assertNotEqual(old, delivery.status(self.db)["writing"]["id"])

    def test_independent_delivery_and_restart(self):
        seen = []
        def writing(wanted, state):
            seen.append(list(wanted))
            if len(seen) == 1:
                raise OSError("network")
            return {"project":"test"}

        def run(status):
            review = dict(record=DOC, status=status, source_url="https://example.org",
                          license_url="https://example.org", checked="2000-01-01",
                          expires="2100-01-01", doi="10.1234/example")
            with patch.object(sub, "BASE", self.base), patch.object(sub, "check_publisher"), \
                    patch.object(sub, "notice_count", return_value=0), \
                    patch.object(sub, "sync_writing", side_effect=writing), \
                    patch.object(sub, "sync_eval", return_value={"dataset":"id"}):
                return sub.deliver(self.db, "v", [DOC, QA], {"b":review}, {})
        report = run("checked")
        self.assertEqual(report["delivery"]["writing"]["state"], "failed")
        self.assertEqual(report["delivery"]["evaluation"]["state"], "ack")
        self.db.close()
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.assertEqual(run("withdrawn")["delivery"]["writing"]["state"], "ack")
        self.assertEqual(seen, [["b"], []])
        self.assertEqual(delivery.Catalog(self.path).delivery()["writing"]["receipt"]["project"], "test")

    def test_evaluation_requires_exact_readback(self):
        store = []
        def api(url, body=None, headers=None):
            if url.endswith("/health"):
                return {"service_profile":"writing"}
            if body:
                store.append(dict(id="set", body=body))
            return store
        with patch.object(sub, "call", side_effect=api):
            sub.sync_eval([QA], "v")
            sub.sync_eval([QA], "v")
            self.assertEqual(len(store), 1)
            store[0]["body"]["cases"][0]["expected"] = {"answer":"wrong"}
            with self.assertRaisesRegex(ValueError, "readback"):
                sub.sync_eval([QA], "v")

    def test_writing_removals_and_unchanged_rows(self):
        evidence = dict(DOC, level="abstract", kind="literature", title="test", source="AI-DATA/b")
        items = [evidence, dict(evidence, source="AI-DATA/c", id="c")]
        posts = []
        def api(url, body=None, headers=None):
            if body:
                posts.append(body)
                items.pop()
            return {"project":{"profile":{"title":sub.TITLE}, "evidence":items}}
        with patch.object(sub, "call", side_effect=api):
            sub.sync_writing({"b":evidence},{"project":"site"})
            sub.sync_writing({"b":evidence},{"project":"site"})
            self.assertEqual(posts, [{"id":"c"}])

    def test_lost_response_recovered(self):
        store = []
        def api(url, body=None, headers=None):
            if url.endswith("/health"):
                return {"service_profile":"writing"}
            if body:
                store.append(dict(id="x", body=body))
                raise TimeoutError()
            return store
        with patch.object(sub, "call", side_effect=api):
            with self.assertRaises(TimeoutError):
                sub.sync_eval([QA],"v")
            self.assertEqual(sub.sync_eval([QA],"v")["dataset"], "x")
        self.assertEqual(len(store), 1)


    def test_derived_regression_subsets_are_not_originals(self):
        original = dict(id="base",body={"snapshot":"v","cases": sub.eval_cases([QA])})
        derivatives = [dict(id="z",body={"snapshot":"v","cases":[],k:"source"})
                       for k in ("source_run_id","live_source_dataset")]
        with patch.object(sub, "call", side_effect=[{"service_profile":"writing"}, derivatives+[original]]):
            self.assertEqual(sub.sync_eval([QA],"v")["dataset"], "base")
        with patch.object(sub, "call", side_effect=[{"service_profile":"writing"}, [original,original]]):
            with self.assertRaisesRegex(ValueError,"readback"):
                sub.sync_eval([QA],"v")

    def test_survives_interrupted_attempt(self):
        jobs = delivery.stage(self.db,"v", {"writing":{}})
        def abort():
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            delivery.attempt(self.db,jobs["writing"],abort)
        with closing(sqlite3.connect(self.path)) as db:
            again = delivery.stage(db,"v", {"writing":{}})
            self.assertEqual(again["writing"]["state"], "running")
            delivery.attempt(db,again["writing"],lambda:dict(project="test"))
            self.assertEqual(delivery.status(db)["writing"]["attempts"],2)
            self.assertEqual(delivery.status(db)["writing"]["state"],"ack")

    def test_malformed_writing_target_does_not_block_evaluation(self):
        with patch.object(sub, "BASE", self.base), patch.object(sub, "sync_eval",return_value={"dataset":"id"}):
            (self.base/"subscription-state.json").write_text("{",encoding="utf8")
            result = sub.deliver(self.db,"v",[QA],{},None)
            self.assertEqual(result["delivery"]["writing"]["state"],"failed")
            self.assertEqual(result["delivery"]["evaluation"]["state"],"ack")

    def test_writing_metadata_mismatch(self):
        item = dict(DOC,level="excerpt", kind="literature",source="AI-DATA/b",title="test")
        project = dict(profile=dict(title=sub.TITLE),evidence=[dict(item, locator="wrong")])
        with patch.object(sub,"call",return_value={"project":project}):
            with self.assertRaisesRegex(ValueError,"readback"):
                sub.sync_writing({"b":item},dict(project="site"))

    def test_invalid_manifest_no_partial_history(self):
        v = publish(self.db, [json.dumps(QA)])
        with self.assertRaises(ValueError):
            publish(self.db, [json.dumps(QA), json.dumps(dict(QA,id="c",split="train"))])
        self.assertEqual([r["version"] for r in delivery.Catalog(self.path).history()], [v])

    def test_existing_fulltext_is_corrected_and_read_back(self):
        item = dict(DOC,level="excerpt",kind="literature",title="test")
        existing = dict(item,level="fulltext",source="AI-DATA/b")
        edits = []
        def api(url,body=None,headers=None):
            if body:
                edits.append(body)
                existing.update(body["item"])
            return dict(project=dict(profile=dict(title=sub.TITLE),evidence=[existing]))
        with patch.object(sub,"call",side_effect=api):
            for _ in range(2):
                sub.sync_writing({"b":item},dict(project="site"))
        self.assertEqual(item["level"],"excerpt")
        self.assertEqual(existing["level"],"abstract")
        self.assertIn("摘录，非全文",existing["locator"])
        self.assertEqual(len(edits),1)
        with self.assertRaisesRegex(ValueError,"truncated"):
            sub.writing_fields("b",dict(item,locator="☃"*200))
        with self.assertRaisesRegex(ValueError,"unsafe"):
            sub.writing_fields("b",dict(item,level="unknown"))
    def test_last_ack_is_not_current_success(self):
        v = publish(self.db, [json.dumps(QA)])
        catalog = delivery.Catalog(self.path)
        self.assertEqual(catalog.impact(v),[])
        jobs = delivery.stage(self.db, v, {"evaluation":[QA]})
        delivery.attempt(self.db,jobs["evaluation"],lambda:dict(dataset="x"))
        def disconnect():
            raise OSError()
        with self.assertRaises(OSError):
            delivery.attempt(self.db,jobs["evaluation"],disconnect)
        self.assertEqual(catalog.delivery()["evaluation"]["state"],"failed")
        self.assertIsNone(catalog.delivery()["evaluation"]["receipt"])
        self.assertEqual(catalog.impact(v)[0]["last_ack"],{"dataset":"x"})
