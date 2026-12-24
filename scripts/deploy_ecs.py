"""ECR にあるイメージを、本番（ECS）に出す。GitHub Actions（.github/workflows/deploy.yml）が main へのマージで動かす。

順番（infra/app/README.md の「本番に出す」）。どこかで失敗したら、その先へは進まない：
    1. 天気の取得のタスク（job）の定義を、新しいイメージで登録する
    2. まだ流していない SQL があれば、RDS のスナップショットを取ってから流す（db_init --check → --migrate）
    3. アプリ（mcp）の定義を新しいイメージで登録し、サービスを入れ替える。立ち上がらなければ ECS が前の版に戻す
    4. 毎日の天気の取得（EventBridge Scheduler）も、新しい job の定義に向ける

イメージ以外の設定（環境変数・メモリなど）は Terraform（infra/app）が持つ。ここでは、今動いている定義を写して、
イメージだけを差し替える。

    AWS_PROFILE=<プロファイル> python scripts/deploy_ecs.py <ECR の URL>:<タグ>
"""
from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

# infra/app の var.name（既定）から決まる名前
NAME = "allergy-log"
CLUSTER = NAME
SERVICE = f"{NAME}-mcp"
SCHEDULE = f"{NAME}-daily-weather"
DATABASE = NAME

DB_INIT = ["python", "-m", "allergy_log.db_init"]
CHECK_PENDING = 10  # db_init --check の終了コード：まだ流していない SQL がある（db_init.CHECK_PENDING と同じ）

ROLLOUT_TIMEOUT = 20 * 60  # 秒。立ち上がらないとき、ECS が前の版に戻すまで待てる長さ
ROLLOUT_INTERVAL = 10

# describe の答えにだけあり、登録のときには渡せない項目
READ_ONLY_KEYS = frozenset({
    "taskDefinitionArn", "revision", "status", "requiresAttributes", "compatibilities",
    "registeredAt", "registeredBy", "deregisteredAt", "deleteRequestedAt",
})
SCHEDULE_READ_ONLY_KEYS = frozenset({"Arn", "CreationDate", "LastModificationDate", "ResponseMetadata"})


class DeployError(Exception):
    """配信を止める理由。"""


@dataclass
class Aws:
    ecs: Any
    rds: Any
    scheduler: Any


# ---- タスク定義 ----

def image_of(definition: dict) -> str:
    return definition["containerDefinitions"][0]["image"]


def describe_definition(aws: Aws, arn: str) -> tuple[dict, list[dict]]:
    res = aws.ecs.describe_task_definition(taskDefinition=arn, include=["TAGS"])
    return res["taskDefinition"], res.get("tags", [])


def register_with_image(aws: Aws, arn: str, image: str) -> str:
    """今の定義を写し、イメージだけを替えた新しい版を登録する。もう同じイメージなら、登録せずにそのまま返す。"""
    current, tags = describe_definition(aws, arn)
    if image_of(current) == image:
        return arn
    new = {key: value for key, value in current.items() if key not in READ_ONLY_KEYS}
    container = dict(new["containerDefinitions"][0], image=image)
    new["containerDefinitions"] = [container]
    if tags:
        new["tags"] = tags
    registered = aws.ecs.register_task_definition(**new)
    return registered["taskDefinition"]["taskDefinitionArn"]


# ---- 1回きりのタスク（db_init） ----

def run_db_init(aws: Aws, definition_arn: str, network: dict, option: str) -> int:
    """job のタスクで db_init を動かし、終わるのを待って、終了コードを返す。"""
    res = aws.ecs.run_task(
        cluster=CLUSTER,
        taskDefinition=definition_arn,
        launchType="FARGATE",
        networkConfiguration=network,
        overrides={"containerOverrides": [{"name": "job", "command": [*DB_INIT, option]}]},
    )
    if not res["tasks"]:
        raise DeployError(f"db_init {option} のタスクを始められませんでした: {res.get('failures')}")
    task_arn = res["tasks"][0]["taskArn"]
    aws.ecs.get_waiter("tasks_stopped").wait(cluster=CLUSTER, tasks=[task_arn])

    task = aws.ecs.describe_tasks(cluster=CLUSTER, tasks=[task_arn])["tasks"][0]
    exit_code = task["containers"][0].get("exitCode")
    if exit_code is None:
        raise DeployError(f"db_init {option} が動く前に止まりました: {task.get('stoppedReason')}")
    task_id = task_arn.rsplit("/", 1)[-1]
    print(f"  db_init {option}: 終了コード {exit_code}（ログ：/ecs/{NAME} の ecs/job/{task_id}）")
    return exit_code


def take_snapshot(aws: Aws, stamp: str) -> None:
    snapshot_id = f"{NAME}-before-{stamp}"
    print(f"  スナップショット {snapshot_id} を取ります")
    aws.rds.create_db_snapshot(DBInstanceIdentifier=DATABASE, DBSnapshotIdentifier=snapshot_id)
    aws.rds.get_waiter("db_snapshot_available").wait(
        DBInstanceIdentifier=DATABASE, DBSnapshotIdentifier=snapshot_id)


def migrate(aws: Aws, job_arn: str, network: dict, stamp: str) -> None:
    code = run_db_init(aws, job_arn, network, "--check")
    if code == 0:
        print("  流す SQL はありません")
        return
    if code != CHECK_PENDING:
        raise DeployError("DB の状態を確かめられませんでした。DB もアプリも変えていません")
    take_snapshot(aws, stamp)
    if run_db_init(aws, job_arn, network, "--migrate") != 0:
        raise DeployError("SQL を流せませんでした。アプリは前の版のままです")


# ---- アプリの入れ替え ----

def find_service(aws: Aws) -> dict:
    services = aws.ecs.describe_services(cluster=CLUSTER, services=[SERVICE])["services"]
    if not services or services[0]["status"] != "ACTIVE":
        raise DeployError(f"ECS のサービス {SERVICE} がありません")
    return services[0]


def wait_rollout(aws: Aws, definition_arn: str) -> None:
    """新しい版に入れ替わるまで待つ。ECS が前の版に戻したら失敗にする。"""
    deadline = time.monotonic() + ROLLOUT_TIMEOUT
    while time.monotonic() < deadline:
        deployments = find_service(aws)["deployments"]
        ours = [d for d in deployments if d["taskDefinition"] == definition_arn]
        state = ours[0].get("rolloutState") if ours else "FAILED"
        if state == "FAILED":
            raise DeployError("新しい版が立ち上がらず、ECS が前の版に戻しました")
        if state == "COMPLETED":
            return
        time.sleep(ROLLOUT_INTERVAL)
    raise DeployError("新しい版への入れ替えが、時間内に終わりませんでした")


def point_schedule(aws: Aws, schedule: dict, job_arn: str) -> None:
    """毎日の天気の取得を、新しい定義に向ける。update_schedule は丸ごとの置き換えなので、今の設定を全部渡す。"""
    new = {key: value for key, value in schedule.items() if key not in SCHEDULE_READ_ONLY_KEYS}
    ecs_parameters = dict(new["Target"]["EcsParameters"], TaskDefinitionArn=job_arn)
    new["Target"] = dict(new["Target"], EcsParameters=ecs_parameters)
    aws.scheduler.update_schedule(**new)


# ---- 全体 ----

def deploy(aws: Aws, image: str, stamp: str) -> bool:
    """image を本番に出す。もう出ていれば何もせず False を返す。"""
    service = find_service(aws)
    schedule = aws.scheduler.get_schedule(Name=SCHEDULE)
    app_arn = service["taskDefinition"]
    job_arn = schedule["Target"]["EcsParameters"]["TaskDefinitionArn"]
    running = {image_of(describe_definition(aws, arn)[0]) for arn in (app_arn, job_arn)}
    if running == {image}:
        print("このイメージは、もう本番で動いています")
        return False

    print("1/4 天気の取得のタスク（job）の定義を登録します")
    new_job_arn = register_with_image(aws, job_arn, image)

    print("2/4 DB に流す SQL があるか確かめます")
    migrate(aws, new_job_arn, service["networkConfiguration"], stamp)

    print("3/4 アプリを入れ替えます")
    new_app_arn = register_with_image(aws, app_arn, image)
    aws.ecs.update_service(cluster=CLUSTER, service=SERVICE, taskDefinition=new_app_arn)
    wait_rollout(aws, new_app_arn)

    print("4/4 毎日の天気の取得を、新しい版に向けます")
    point_schedule(aws, schedule, new_job_arn)
    print(f"本番に出しました: {image}")
    return True


def main() -> None:
    parser = argparse.ArgumentParser(description="ECR にあるイメージを、本番（ECS）に出す")
    parser.add_argument("image", help="<ECR の URL>:<タグ>")
    args = parser.parse_args()

    import boto3  # 試験では使わないので、ここで読み込む

    aws = Aws(ecs=boto3.client("ecs"), rds=boto3.client("rds"), scheduler=boto3.client("scheduler"))
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    try:
        deploy(aws, args.image, stamp)
    except DeployError as e:
        sys.exit(f"配信を止めました: {e}")


if __name__ == "__main__":
    main()
