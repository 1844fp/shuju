import unittest
from infrastructure.ai_model_assessment import compare,digest


class ModelAssessmentTest(unittest.TestCase):
    def test_consensus_and_missing_positive(self):
        manifest={"pairs":[{"id":"p","model":"different"}]}
        a={"model":"a","batch":digest(manifest),"labels":{"p":"different"}}
        b=dict(a,model="b")
        result=compare(manifest,a,b)
        self.assertEqual(result["agreement_count"],1)
        self.assertIsNone(result["relative_to_reference_model"]["matcher"]["recall"])
        self.assertEqual(compare(manifest,a,dict(b,labels={"p":"same"}))["disagreement_ids"],["p"])
        for invalid in (a,dict(b,batch="other"),dict(b,labels={})):
            with self.assertRaises(ValueError):
                compare(manifest,a,invalid)