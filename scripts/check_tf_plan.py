"""terraform の plan（show -json）を読み、消す・作り直すものがあれば止める。GitHub Actions の自動の apply の前に使う。

公開リポジトリのログに出るので、出すのはリソースの名前と操作だけ（値は出さない）。
使い方：python scripts/check_tf_plan.py plan.json
"""
from __future__ import annotations

import json
import sys

# 消えても、記録・URL・通信に影響しないもの。タスク定義は、設定を変えるたびに作り直しになる
SAFE_TO_DELETE = {
    "aws_cloudwatch_log_metric_filter",
    "aws_cloudwatch_metric_alarm",
    "aws_ecs_task_definition",
}


def summarize(plan: dict) -> tuple[list[str], list[str]]:
    """(変更の一覧, 止める理由になるもの)。"""
    changes, blocked = [], []
    for r in plan.get("resource_changes", []):
        actions = r["change"]["actions"]
        if r.get("mode") == "data" or actions in (["no-op"], ["read"]):
            continue
        line = f"{'+'.join(actions)}: {r['address']}"
        changes.append(line)
        # forget（台帳から外すだけ）も、知らないうちに管理から外れるので止める
        if ({"delete", "forget"} & set(actions)) and r["type"] not in SAFE_TO_DELETE:
            blocked.append(line)
    return changes, blocked


def main(path: str) -> int:
    with open(path, encoding="utf-8") as f:
        changes, blocked = summarize(json.load(f))
    print("\n".join(changes) or "AWS の設定の変更はありません")
    if blocked:
        print("\n消す・作り直すものがあるので、止めました（何も変えていません）：\n" + "\n".join(blocked))
        print("これでよければ、Mac から terraform apply する（infra/app/README.md の「AWS の設定を変える」）")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
