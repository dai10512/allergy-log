"""scripts/check_tf_plan.py：自動の apply で、消す・作り直すものを止めること。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import check_tf_plan  # noqa: E402


def change(kind: str, *actions: str, mode: str = "managed") -> dict:
    return {"address": f"{kind}.x", "type": kind, "mode": mode,
            "change": {"actions": list(actions), "after": {"email": "secret@example.com"}}}


class CheckTfPlanTest(unittest.TestCase):
    def summarize(self, *changes: dict):
        return check_tf_plan.summarize({"resource_changes": list(changes)})

    def test_create_and_update_pass(self):
        changes, blocked = self.summarize(change("aws_sns_topic", "create"), change("aws_db_instance", "update"))
        self.assertEqual(changes, ["create: aws_sns_topic.x", "update: aws_db_instance.x"])
        self.assertEqual(blocked, [])

    def test_delete_and_replace_are_blocked(self):
        for actions in (["delete"], ["delete", "create"], ["create", "delete"], ["forget"]):
            with self.subTest(actions):
                self.assertEqual(len(self.summarize(change("aws_db_instance", *actions))[1]), 1)

    def test_task_definition_replace_passes(self):
        self.assertEqual(self.summarize(change("aws_ecs_task_definition", "delete", "create"))[1], [])

    def test_no_op_and_data_are_ignored(self):
        self.assertEqual(self.summarize(change("aws_vpc", "no-op"), change("aws_x", "read", mode="data")), ([], []))
        self.assertEqual(check_tf_plan.summarize({}), ([], []))

    def test_values_are_not_shown(self):
        self.assertNotIn("secret", str(self.summarize(change("aws_sns_topic_subscription", "delete"))))


if __name__ == "__main__":
    unittest.main()
