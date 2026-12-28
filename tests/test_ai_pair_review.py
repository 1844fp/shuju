import io
import json
import sqlite3
import unittest
from contextlib import closing

from infrastructure import ai_pair_review as reviews
from infrastructure.ai_data import publish


def lines(*rows):
    return io.StringIO("\n".join(json.dumps(r,ensure_ascii=False) for r in rows))


class PairReviewTest(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.a=dict(kind="evaluation",id="a",prompt="如何修改手机号",answer="A",split="train",
                    rubric="按操作步骤",rights="synthetic",source="测试")
        self.b=dict(self.a,id="b",prompt="怎么更换绑定的手机号码",split="test")

    def test_review_replay_and_revision(self):
        self.a["prompt"]="材料未提供样本量，不得补造样本量和显著性"
        self.b["prompt"]="样本量和显著性都无依据，不要补写"
        for rows in ((self.a,self.b),(self.b,self.a)):
            with self.assertRaisesRegex(ValueError,"1 unresolved"):
                publish(self.db,lines(*rows))
        key,=self.db.execute("select fingerprint from ai_pair_review").fetchone()
        self.assertEqual(self.db.execute("select count(*) from ai_pair_review").fetchone()[0],1)
        self.assertEqual(self.db.execute("select count(*) from snapshot").fetchone()[0],0)
        reviews.resolve(self.db,key,"different","sandbox reviewer","模拟不同操作范围")
        version=publish(self.db,lines(self.b,self.a))
        self.assertEqual(version,publish(self.db,lines(self.a,self.b)))
        changed=dict(self.b,prompt="完全不同的新问法",answer="B")
        with self.assertRaisesRegex(ValueError,"unresolved"):
            publish(self.db,lines(self.a,changed))
        with self.assertRaisesRegex(ValueError,"conflicting"):
            reviews.resolve(self.db,key,"same","other","测试冲突")

    def test_manual_missed_pair_and_hard_rules(self):
        b=dict(self.b,prompt="哪一项字段需要再次确认")
        reviews.setup(self.db)
        key=reviews.enqueue(self.db,self.a,b,"manual")
        reviews.resolve(self.db,key,"same","sandbox reviewer","模拟确认同源")
        with self.assertRaisesRegex(ValueError,"same-intent"):
            publish(self.db,lines(self.a,b))
        publish(self.db,lines(self.a,dict(b,split="train")))
        exact=dict(b,prompt=self.a["prompt"])
        key=reviews.enqueue(self.db,self.a,exact,"manual")
        reviews.resolve(self.db,key,"different","sandbox reviewer","测试硬约束")
        with self.assertRaisesRegex(ValueError,"identical"):
            publish(self.db,lines(self.a,exact))
