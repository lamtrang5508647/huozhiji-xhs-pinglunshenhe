"""Host-model decisions may interpret text, but never create platform evidence."""
import unittest

from huozhiji_audit import review, semantic_review_queue


class SemanticAdjudicationTests(unittest.TestCase):
    def setUp(self):
        self.row = {
            "case_id": "source.xlsx:产品A:2",
            "source_file": "source.xlsx",
            "source_sheet": "产品A",
            "source_row": 2,
            "platform": "xiaohongshu",
            "target_key": "note-1",
            "comment_type": "text",
            "comment_text": "大概半年，长了5cm。",
            "expected_amount": "1.50",
        }
        self.observations = [{
            "platform": "xiaohongshu",
            "target_key": "note-1",
            "capture_status": "ok",
            "capture_complete": True,
            "image_detection_complete": True,
            "comments": [
                {"comment_id": "parent", "text": "不相关的父评论", "has_image": False},
                {"comment_id": "child", "text": "大概半年，张了5厘米", "parent_comment_id": "parent",
                 "parent_text": "不相关的父评论", "has_image": False},
            ],
        }]

    def _decision(self, queue, *, confidence="high", candidate_ref=None, case_id=None, model="6.3"):
        task = queue["targets"][0]["tasks"][0]
        comments = queue["targets"][0]["comments"]
        comment = next((item for item in comments if "张了" in item["text"]), comments[-1])
        return {
            "model": model,
            "decisions": [{
                "case_id": case_id or task["case_id"],
                "decision": "match",
                "candidate_ref": candidate_ref or comment["candidate_ref"],
                "confidence": confidence,
                "reason": "同帖可见文本语义一致，数字和单位一致。",
            }],
        }

    def test_queue_contains_only_failed_text_tasks_and_visible_comments(self):
        queue = semantic_review_queue([self.row], self.observations)
        self.assertEqual(queue["summary"], {"tasks": 1, "targets": 1})
        self.assertEqual(queue["targets"][0]["tasks"][0]["case_id"], self.row["case_id"])
        comments = queue["targets"][0]["comments"]
        self.assertEqual({item["text"] for item in comments}, {"不相关的父评论", "大概半年，张了5厘米"})
        self.assertNotIn("comment_id", comments[0])

    def test_high_confidence_same_post_child_match_becomes_success(self):
        queue = semantic_review_queue([self.row], self.observations)
        result = review([self.row], self.observations, semantic_decisions=self._decision(queue))
        row = result["results"][0]
        self.assertEqual(row["triage"], "成功")
        self.assertEqual(row["status"], "verified")
        self.assertEqual(row["approved_amount"], "1.50")
        self.assertIn("model_semantic_text_match", row["reason_codes"])
        self.assertEqual(row["semantic_adjudication"]["model"], "6.3")
        self.assertEqual(result["summary"]["semantic_adjudication_count"], 1)

    def test_exact_match_skips_model_queue(self):
        exact = [dict(self.observations[0], comments=[{"comment_id": "exact", "text": self.row["comment_text"],
                                                       "has_image": False}])]
        queue = semantic_review_queue([self.row], exact)
        self.assertEqual(queue["summary"], {"tasks": 0, "targets": 0})

    def test_model_cannot_create_candidate_or_cross_post_match(self):
        queue = semantic_review_queue([self.row], self.observations)
        decision = self._decision(queue, candidate_ref="0" * 64)
        with self.assertRaisesRegex(ValueError, "semantic_candidate_not_visible_on_assigned_post"):
            review([self.row], self.observations, semantic_decisions=decision)

        other_post = [dict(self.observations[0], target_key="note-2")]
        decision = self._decision(queue)
        with self.assertRaisesRegex(ValueError, "semantic_candidate_not_visible_on_assigned_post"):
            review([dict(self.row, target_key="note-2")], other_post, semantic_decisions=decision)

    def test_low_confidence_match_is_rejected(self):
        queue = semantic_review_queue([self.row], self.observations)
        with self.assertRaisesRegex(ValueError, "semantic_match_requires_high_confidence"):
            review([self.row], self.observations, semantic_decisions=self._decision(queue, confidence="medium"))

    def test_model_cannot_override_numbers_or_negation(self):
        altered = [dict(self.observations[0], comments=[
            {"comment_id": "near", "text": "大概半年，张了6厘米。", "has_image": False}
        ])]
        queue = semantic_review_queue([self.row], altered)
        decision = self._decision(queue)
        with self.assertRaisesRegex(ValueError, "semantic_critical_tokens_mismatch"):
            review([self.row], altered, semantic_decisions=decision)

        negation_row = dict(self.row, comment_text="大概半年，没有长5cm。")
        negation_capture = [dict(self.observations[0], comments=[
            {"comment_id": "negation", "text": "大概半年，有长5厘米。", "has_image": False}
        ])]
        negation_queue = semantic_review_queue([negation_row], negation_capture)
        with self.assertRaisesRegex(ValueError, "semantic_critical_tokens_mismatch"):
            review([negation_row], negation_capture, semantic_decisions=self._decision(negation_queue))

    def test_equivalent_quantity_notation_is_allowed(self):
        equivalent = [dict(self.observations[0], comments=[
            {"comment_id": "equivalent", "text": "大概6个月，张了50毫米。", "has_image": False}
        ])]
        queue = semantic_review_queue([self.row], equivalent)
        result = review([self.row], equivalent, semantic_decisions=self._decision(queue))
        self.assertEqual(result["results"][0]["triage"], "成功")

    def test_failure_rows_from_first_pass_are_not_reopened_on_second_pass(self):
        prior = dict(self.row, prior_review={"triage": "失败", "raw_category": "失败", "amount": "0.00"})
        queue = semantic_review_queue([prior], self.observations)
        self.assertEqual(queue["summary"], {"tasks": 0, "targets": 0})


if __name__ == "__main__":
    unittest.main()
