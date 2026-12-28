import unittest
from infrastructure.ai_data import normalized, matches, writing_intent


class WritingIntentTest(unittest.TestCase):
    def test_variants(self):
        for a,b in [
            ("材料未提供样本量，不得补造样本量和显著性","样本量和显著性都无依据，不要补写"),
            ("修改措辞时保留引用[12]","润色时不要把引用[12]换成其他编号"),
            ("只补写缺失章节，已完成的保持原样","恢复任务时跳过已完成的章节，只补缺失章节"),
        ]:
            self.assertTrue(matches(normalized(a),normalized(b)))
        self.assertFalse(matches(normalized("润色时保留引用[12]"),normalized("润色时保留引用[2]")))
        self.assertIsNone(writing_intent(normalized("润色时保留引用[12]，并删除结论")))