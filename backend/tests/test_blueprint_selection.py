import unittest

from app.services.selector import select_blueprint_questions


def question(qid, status="APPROVED", topic="Algebra", bloom="Apply"):
    return {
        "question_id": qid,
        "classification_status": status,
        "topic": topic,
        "bloom_level": bloom,
    }


class BlueprintSelectionTests(unittest.TestCase):
    def test_topic_and_bloom_targets_select_distinct_approved_questions(self):
        bank = [
            question("a", bloom="Apply"), question("b", bloom="Analyze"),
            question("c", topic="Geometry", bloom="Apply"),
            question("held", status="HELD", bloom="Apply"),
        ]
        chosen = select_blueprint_questions(bank, {
            "number_of_questions": 2,
            "topics": ["Algebra"],
            "bloom_distribution": {"Apply": 1, "Analyze": 1},
        })
        self.assertEqual({q["question_id"] for q in chosen}, {"a", "b"})
        self.assertEqual(len({q["question_id"] for q in chosen}), 2)
        self.assertTrue(all(q["classification_status"] == "APPROVED" for q in chosen))

    def test_held_questions_do_not_satisfy_bloom_shortage(self):
        with self.assertRaisesRegex(ValueError, "Insufficient approved questions"):
            select_blueprint_questions(
                [question("held", status="HELD")],
                {"number_of_questions": 1, "bloom_distribution": {"Apply": 1}},
            )

    def test_shortage_explains_topic_bloom_and_review_status_counts(self):
        questions = [
            question("held-1", status="HELD", topic=None, bloom=None),
            question("other", topic="Geometry", bloom="Apply"),
        ]
        with self.assertRaisesRegex(ValueError, "Insufficient approved questions") as caught:
            select_blueprint_questions(questions, {
                "number_of_questions": 1, "topics": ["Algebra"],
                "bloom_distribution": {"Remember": 1},
            })
        message = str(caught.exception)
        self.assertIn("Topics requested: Algebra", message)
        self.assertIn("HELD=1", message)
        self.assertIn("Whole-bank counts by topic/status: Geometry/APPROVED=1, Unspecified/HELD=1", message)
        self.assertIn("Approved counts by topic/Bloom: Geometry/Apply=1", message)

    def test_duplicate_question_ids_are_not_selected_twice(self):
        with self.assertRaisesRegex(ValueError, "distinct approved questions"):
            select_blueprint_questions(
                [question("same"), question("same")],
                {"number_of_questions": 2},
            )


if __name__ == "__main__":
    unittest.main()
