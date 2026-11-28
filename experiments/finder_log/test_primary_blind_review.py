import unittest

from context import digest
from lock_fin_der_cohort import necessary_passages
from primary_blind_review import blind, score


class ReviewTest(unittest.TestCase):
    def test_alternative_single_passage_does_not_count_as_multi(self):
        lines = {"p0:0": "a", "p1:0": "b", "p2:0": "a", "p2:1": "b"}
        claims = [{"text": "a", "support_sets": [["p0:0"], ["p2:0"]]},
                  {"text": "b", "support_sets": [["p1:0"], ["p2:1"]]}]
        self.assertEqual(necessary_passages(claims, lines), (set(), {"p2"}))
        self.assertEqual(necessary_passages([{"text": "difference", "support_sets": [["p0:0", "p1:0"]]}], lines),
                         ({"p0", "p1"}, set()))

    def test_matched_arms_and_claim_level_citations(self):
        reviews = {"items": [{"id": "q", "decision": "accepted", "required_claims": [
            {"support_sets": [["p0:0", "p1:0"]]}
        ]}]}
        cohort = {"cases": [{"id": "q", "group": "multi", "query_hash": "q", "source_hash": "s"}],
                  "review_manifest_sha256": digest(reviews)}
        cohort["cohort_hash"] = digest(cohort)
        shared = {"case": "q", "query_hash": "q", "source_hash": "s",
                  "model_digest": "m", "budget_digest": "b", "seed": 1, "answer": "draft"}
        trials = [shared | {"arm": arm} for arm in ("star", "routed")]
        with self.assertRaisesRegex(ValueError, "must match"):
            blind(cohort, [trials[0], trials[1] | {"budget_digest": "changed"}], {"star", "routed"})
        packet, key = blind(cohort, trials, {"star", "routed"})
        self.assertTrue(all(set(row) == {"id", "case", "answer"} for row in packet["rows"]))
        grades = [{"id": ident, "answer_correct": True, "extra_material_error": False,
                   "claims": [{"correct": True, "verified_original_support": True,
                               "cited_line_ids": ["p0:0", "p1:0"] if data["arm"] == "star" else ["p0:0"]}]}
                  for ident, data in key.items()]
        self.assertEqual(score(cohort, reviews, key, grades)["paired"], {"q": {"star": True, "routed": False}})
