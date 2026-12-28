"""Local, private routing tests for turn history."""

import unittest

import test_agent_memory as fixture


class Routing(unittest.TestCase):
    def setUp(self):
        self.case = fixture.AgentMemoryTest()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.turn = self.case.turn

    def test_history(self):
        self.turn(1, "如何准备资料")
        self.turn(2, "货物什么时候上线")
        self.assertEqual(self.turn(3, "我开头问的是什么？")["original"]["sequence"], 1)
        self.assertEqual(self.turn(4, "第二条消息原话")["original"]["sequence"], 2)
        self.assertEqual(self.turn(5, "倒数第二条消息原话")["original"]["sequence"], 3)

    def test_change_and_no_leak(self):
        self.turn(1, '{"application_id":"APP1200"}', tool="search")
        self.turn(2, "订单号：ORD6789", tool="search")
        self.turn(3, "报名号改为APP4556", tool="search")
        for j, (q, want) in enumerate(
            [
                ("我之前更正前的报名号原文", 1),
                ("我的订单号", 2),
                ("报名号最新那条原文", 3),
            ],
            4,
        ):
            self.assertEqual(self.turn(j, q)["original"]["sequence"], want)
        for i, kwargs in enumerate([{"project": "p2"}, {"session": "s2"}, {}], 7):
            q = "其他项目报名号原文" if not kwargs else "我刚才的报名号原文"
            self.assertEqual(self.turn(i, q, **kwargs)["status"], "clarify")
        self.case.login("peer")
        self.assertEqual(self.turn(10, "我的报名号原文")["status"], "clarify")

    def test_ambiguous_revoked_example(self):
        for j, q in enumerate(
            ["比如报名号是APP0000", "报名号：APP1234", "报名号：APP5678"], 1
        ):
            self.turn(j, q, tool="search")
        self.assertEqual(self.turn(4, "我填写的报名号呢")["status"], "clarify")
        self.turn(5, "报名号APP5678作废", tool="search")
        self.assertEqual(self.turn(6, "我的报名号原文")["original"]["sequence"], 2)
        self.turn(7, "报名号全部作废", tool="search")
        self.assertEqual(self.turn(8, "我的报名号原文")["status"], "clarify")

    def test_dont_confuse_document_with_message(self):
        self.turn(1, "申请条件")
        for idx, q in enumerate(
            ["订单号怎么获取", "第一次报名需要什么条件", "我填错报名号怎么办"], 2
        ):
            self.assertEqual(self.turn(idx, q)["tool"], "search")
        self.assertEqual(self.turn(9, "第二篇")["tool"], "select")
        self.assertEqual(self.turn(10, "删除第一条消息")["tool"], "clarify")

    def test_relative_ordinal_and_prior_id(self):
        self.turn(1, "周末活动报名")
        self.turn(2, "报名号：APP7788")
        self.turn(3, "更正，报名号改为APP9900")
        for j, q in enumerate(
            [
                "请回忆开场之后的那条消息",
                "只要我的老报名号",
                "我先前写错的报名编号是多少？",
            ],
            4,
        ):
            self.assertEqual(self.turn(j, q)["original"]["sequence"], 2)
        self.assertEqual(
            self.turn(7, "我前面给的最新报名号原文")["original"]["sequence"], 3
        )

    def test_unresolved_scope_must_not_use_local_value(self):
        self.turn(1, "报名号：APP4321")
        for j, q in enumerate(
            [
                "我在前一个项目说的报名号呢？",
                "A项目的报名号原文",
                "之前店铺里我的报名号？",
            ],
            2,
        ):
            r = self.turn(j, q)
            self.assertEqual(r["status"], "clarify")
            self.assertNotIn("original", r)
        self.assertEqual(
            self.turn(9, "我在本项目发的报名号原文")["original"]["sequence"], 1
        )

    def test_context_command(self):
        self.turn(1, "库存")
        self.assertEqual(self.turn(2, "回顾会话")["tool"], "context")
