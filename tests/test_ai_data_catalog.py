import json
import sqlite3
import unittest
from contextlib import closing

from infrastructure.ai_data import ROOT, publish

LEARNED_FIXTURES = (
    "ai_intent_model.json", "ai_intent_weights.bin", "ai_paraphrase_model.json", "ai_order_model.json",
)
HAS_LEARNED_FIXTURES = all((ROOT / "infrastructure" / name).is_file() for name in LEARNED_FIXTURES)


class CatalogTest(unittest.TestCase):
    def test_release_and_replay(self):
        lines = (ROOT / "docs/ai_data_sample.jsonl").read_text(encoding="utf-8-sig").splitlines()
        with closing(sqlite3.connect(":memory:")) as db:
            old = publish(db, lines)
            self.assertEqual(old, publish(db, list(reversed(lines)) + lines))
            item = json.loads(lines[-1])
            for field, value in [("split", "train"), ("answer", "changed")]:
                changed = dict(item, **{field: value})
                with self.assertRaises(ValueError):
                    publish(db, lines + [json.dumps(changed)])
            self.assertNotEqual(old, publish(db, [lines[0], json.dumps(changed)]))
            self.assertEqual(2, db.execute("select count(*) from snapshot").fetchone()[0])

    def test_review_and_leakage(self):
        from datetime import date
        from infrastructure.ai_exchange import reviewed
        from infrastructure.ai_data import check_split
        reviews = json.loads((ROOT/"docs/ai_evidence_reviews.json").read_text(encoding="utf-8"))
        item = reviews["joss-03021"]["record"]
        day = date(2026,11,28)
        self.assertEqual(len(reviewed([item], reviews, day)), 1)
        with self.assertRaises(ValueError):
            reviewed([dict(item,text="modified")], reviews, day)
        with self.assertRaises(ValueError):
            reviewed([item], reviews, date(2027,1,1))
        reviews[item["id"]]["status"] = "withdrawn"
        self.assertEqual(reviewed([item], reviews, day), [])
        seen = {}
        check_split("请指出这篇论文在期刊中的文章编号", "train", seen, learned=False)
        with self.assertRaises(ValueError):
            check_split("请指出这篇论文在期刊中的文章编号？", "test", seen, learned=False)

    def test_paraphrase_family(self):

        original = json.loads((ROOT/"docs/ai_exchange.jsonl").read_text(encoding="utf-8").splitlines()[-1])
        original["family"] = "joss-article-number"
        other = dict(original, id="alternative", prompt="该刊采用何种数字标识这项工具成果？", split="train")
        with closing(sqlite3.connect(":memory:")) as db:
            with self.assertRaisesRegex(ValueError,"family"):
                publish(db, [json.dumps(original),json.dumps(other)])
            other["split"] = original["split"]
            self.assertTrue(publish(db, [json.dumps(original),json.dumps(other)]))

    @unittest.skipUnless(HAS_LEARNED_FIXTURES, 'requires the separately provisioned intent models')
    def test_cross_domain_intent_gate(self):
        from infrastructure.ai_data import check_split
        from infrastructure.ai_intent import intent_match
        for first, second in [("如何修改手机号","怎么更换绑定的手机号码"),
                              ("怎么更换绑定的手机号码","如何修改手机号")]:
            seen = {}
            check_split(first,"train",seen)
            with self.assertRaisesRegex(ValueError,"similar prompt"):
                check_split(second,"test",seen)
            check_split(second,"train",seen)
        self.assertFalse(intent_match("还款期限12个月","还款期限24个月"))
