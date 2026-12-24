"""scripts/deploy_ecs.py の、AWS に繋がないテスト。順番と、失敗したところで止まることを見る。"""
from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path
from unittest import mock

from allergy_log import db_init

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import deploy_ecs  # noqa: E402

OLD, NEW = "ecr/allergy-log:old", "ecr/allergy-log:new"
NETWORK = {"awsvpcConfiguration": {"subnets": ["subnet-1"], "securityGroups": ["sg-1"], "assignPublicIp": "ENABLED"}}


class FakeAws:
    """呼ばれた順を calls に残す、小さな AWS。タスク定義は 名前:版 で持つ。"""

    def __init__(self, exit_codes: dict[str, int | None], rollout: str = "COMPLETED"):
        self.calls: list[str] = []
        self.exit_codes = exit_codes
        self.rollout = rollout
        self.definitions = {
            "mcp:1": {"family": "mcp", "revision": 1, "status": "ACTIVE", "taskDefinitionArn": "mcp:1", "memory": "512",
                      "containerDefinitions": [{"name": "mcp", "image": OLD, "environment": [{"name": "A", "value": "1"}]}]},
            "job:1": {"family": "job", "revision": 1, "status": "ACTIVE", "taskDefinitionArn": "job:1", "memory": "512",
                      "containerDefinitions": [{"name": "job", "image": OLD}]},
        }
        self.serving = "mcp:1"
        self.schedule = {
            "Arn": "arn", "Name": "allergy-log-daily-weather", "ScheduleExpression": "cron(30 8 * * ? *)",
            "ScheduleExpressionTimezone": "Asia/Tokyo", "FlexibleTimeWindow": {"Mode": "OFF"}, "ResponseMetadata": {},
            "Target": {"Arn": "cluster", "RoleArn": "role", "RetryPolicy": {"MaximumRetryAttempts": 2},
                       "EcsParameters": {"TaskDefinitionArn": "job:1", "LaunchType": "FARGATE"}},
        }
        self.command = ""

    def clients(self):
        return deploy_ecs.Aws(ecs=self, rds=self, scheduler=self)

    # ---- ECS ----
    def describe_task_definition(self, taskDefinition, include):
        return {"taskDefinition": self.definitions[taskDefinition], "tags": [{"key": "Project", "value": "allergy-log"}]}

    def register_task_definition(self, **new):
        self.calls.append(f"register {new['family']}")
        self.registered = new
        arn = f"{new['family']}:2"
        self.definitions[arn] = {**new, "taskDefinitionArn": arn}
        return {"taskDefinition": {"taskDefinitionArn": arn}}

    def run_task(self, **kwargs):
        self.command = kwargs["overrides"]["containerOverrides"][0]["command"][-1]
        self.calls.append(f"run {kwargs['taskDefinition']} {self.command}")
        return {"tasks": [{"taskArn": "task/allergy-log/abc"}]}

    def describe_tasks(self, **_):
        container = {"name": "job"}
        if self.exit_codes[self.command] is not None:
            container["exitCode"] = self.exit_codes[self.command]
        return {"tasks": [{"containers": [container], "stoppedReason": "CannotPullContainerError"}]}

    def describe_services(self, **_):
        deployments = [{"taskDefinition": self.serving, "rolloutState": self.rollout}]
        return {"services": [{"status": "ACTIVE", "taskDefinition": self.serving, "deployments": deployments,
                              "networkConfiguration": NETWORK}]}

    def update_service(self, **kwargs):
        self.calls.append(f"update_service {kwargs['taskDefinition']}")
        self.serving = kwargs["taskDefinition"]

    # ---- RDS・Scheduler ----
    def create_db_snapshot(self, **kwargs):
        self.calls.append(f"snapshot {kwargs['DBSnapshotIdentifier']}")

    def get_schedule(self, Name):
        return self.schedule

    def update_schedule(self, **new):
        self.calls.append(f"update_schedule {new['Target']['EcsParameters']['TaskDefinitionArn']}")
        self.new_schedule = new

    def get_waiter(self, _):
        return mock.Mock()


def run(aws: FakeAws, image: str = NEW) -> bool:
    with contextlib.redirect_stdout(io.StringIO()):
        return deploy_ecs.deploy(aws.clients(), image, "20261224-000000")


class DeployTest(unittest.TestCase):
    def test_order_with_migration(self):
        aws = FakeAws({"--check": 10, "--migrate": 0})
        self.assertTrue(run(aws))
        self.assertEqual(aws.calls, [
            "register job", "run job:2 --check", "snapshot allergy-log-before-20261224-000000", "run job:2 --migrate",
            "register mcp", "update_service mcp:2", "update_schedule job:2",
        ])

    def test_no_pending_sql_skips_snapshot(self):
        aws = FakeAws({"--check": 0})
        self.assertTrue(run(aws))
        self.assertEqual(aws.calls, ["register job", "run job:2 --check", "register mcp", "update_service mcp:2",
                                     "update_schedule job:2"])

    def test_failed_migration_leaves_app(self):
        for codes in ({"--check": 1}, {"--check": None}, {"--check": 10, "--migrate": 1}, {"--check": 10, "--migrate": None}):
            with self.subTest(codes=codes):
                aws = FakeAws(codes)
                with self.assertRaises(deploy_ecs.DeployError):
                    run(aws)
                self.assertEqual(aws.serving, "mcp:1")
                self.assertNotIn("update_schedule job:2", aws.calls)

    def test_failed_rollout_leaves_schedule(self):
        aws = FakeAws({"--check": 0}, rollout="FAILED")
        with self.assertRaises(deploy_ecs.DeployError):
            run(aws)
        self.assertNotIn("update_schedule job:2", aws.calls)

    def test_already_deployed_does_nothing(self):
        aws = FakeAws({})
        self.assertFalse(run(aws, OLD))
        self.assertEqual(aws.calls, [])

    def test_only_image_changes(self):
        aws = FakeAws({"--check": 0})
        run(aws)
        self.assertEqual(aws.registered, {
            "family": "mcp", "memory": "512", "tags": [{"key": "Project", "value": "allergy-log"}],
            "containerDefinitions": [{"name": "mcp", "image": NEW, "environment": [{"name": "A", "value": "1"}]}],
        })
        self.assertEqual(aws.definitions["mcp:1"]["containerDefinitions"][0]["image"], OLD)
        expected = {k: v for k, v in aws.schedule.items() if k not in ("Arn", "ResponseMetadata")}
        expected["Target"] = {**expected["Target"], "EcsParameters": {"TaskDefinitionArn": "job:2", "LaunchType": "FARGATE"}}
        self.assertEqual(aws.new_schedule, expected)

    def test_same_exit_code_as_db_init(self):
        self.assertEqual(deploy_ecs.CHECK_PENDING, db_init.CHECK_PENDING)


if __name__ == "__main__":
    unittest.main()
