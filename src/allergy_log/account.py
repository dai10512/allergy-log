"""退会：その人の記録・人の行（同意の記録も一緒に消える）と、Cognito のログインのアカウントを消す。

順番：
  1. 1つの取引の中で、記録（symptom_logs。段階・記録の天気も一緒に消える）と users の行（consents も消える）を消す
  2. DB をコミットする（失敗したら何も消えず、ログインも記録も残る）
  3. そのあと Cognito の AdminDeleteUser でログインのアカウントを消す
3 が失敗したときは、DB の行はもうない。次にログインしようとすると未登録の扱いになり、/token（signup.delete_unregistered_login）が
Cognito のユーザーを自動で消す。警告をログに残し、利用者には「記録は消した。ログインのアカウントは次のログインの試みで消える」と返す
（login_deleted=False）。ログインしないままなら Cognito に残るので、ログインを見て手で消せる。

退会できるのは HTTP（claude.ai からつないだとき）だけ。消す相手は、確かめたアクセストークンの username（Cognito のユーザー名）。
住まいの市区町村（areas）は、ほかの人と共有の表なので消さない（人の行から外れるだけ）。
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from typing import Any

from . import repository

log = logging.getLogger(__name__)

CONFIRM_PHRASE = "退会する"
# 本番の発行者（auth.parse_settings が region と pool から作る形）。手元の試験の作り物の発行者では、退会の道具を出さない
ISSUER_RE = re.compile(r"^https://cognito-idp\.([a-z]{2}(?:-[a-z]+)+-\d)\.amazonaws\.com/([a-z]{2}(?:-[a-z]+)+-\d_[0-9A-Za-z]+)$")


class AccountError(ValueError):
    """退会しなかった理由（そのままユーザーに伝える文）。"""


def cognito_deleter(issuer: str) -> Callable[[str], None] | None:
    """Cognito のユーザーを消す関数。発行者が本番の形でなければ None（退会の道具を出さない）。

    権限は ECS のタスクロール（cognito-idp:AdminDeleteUser。infra/app/ecs.tf）。もう消えていたら、消えたものとして扱う。
    """
    m = ISSUER_RE.match(issuer)
    if not m:
        return None
    region, pool = m.groups()
    if not pool.startswith(region + "_"):  # auth.parse_settings と同じ検査
        return None
    import boto3  # HTTP で動かすときだけ要る（stdio とテストでは読まない）
    from botocore.config import Config

    client = boto3.client("cognito-idp", region_name=region,
                          config=Config(connect_timeout=3, read_timeout=5, retries={"max_attempts": 1}))  # DB の取引を持ったまま待つので短く

    def delete(username: str) -> None:
        try:
            client.admin_delete_user(UserPoolId=pool, Username=username)
        except client.exceptions.UserNotFoundException:
            pass

    return delete


def delete_account(conn, *, user_id: int, sub: str, username: str | None, confirm: str,  # pii:allow（user_id は DB の中の番号）
                   expected_count: int, delete_login: Callable[[str], None]) -> dict[str, Any]:
    """その人を退会させる。confirm が CONFIRM_PHRASE で、expected_count が今の記録の件数のときだけ。

    sub はトークンの sub。users の行の cognito_sub と合わなければ、消さずに戻す（別の人を消さない）。

    確かめに通らないとき・DB のコミットまでに失敗したときは、AccountError か例外で、何も消さない。
    DB を消したあとで Cognito だけ消せなかったときは、例外にせず login_deleted=False を返す。
    """
    if (confirm or "").strip() != CONFIRM_PHRASE:
        raise AccountError(f"退会していません。confirm に「{CONFIRM_PHRASE}」を渡すと退会します")
    if not username:
        raise AccountError("退会していません。ログインのアカウントが分かりません。つなぎ直してから呼び直す")
    current = repository.count_user_records(conn, user_id)
    if expected_count != current:
        raise AccountError(f"退会していません。今の記録は {current} 件です。件数をユーザーに伝えて了承を得てから、"
                           f"expected_count に {current} を渡して呼び直す")
    n = repository.delete_user_records(conn, user_id)
    if n != expected_count:  # 数えてから消すまでの間に記録が増減したら、了承した件数と違うので戻す
        conn.rollback()
        raise AccountError(f"退会していません。確かめている間に件数が {n} 件に変わりました。伝え直して了承を得てから呼び直す")
    if not repository.delete_user(conn, user_id, sub):
        conn.rollback()
        raise AccountError("退会していません。ログインした人と記録の持ち主が合いません。つなぎ直してから呼び直す")
    conn.commit()  # 先に DB を確定する（保存に失敗したら、Cognito は消さず、ログインも記録も残る）
    try:
        delete_login(username)
    except Exception as e:  # noqa: BLE001  AWS の文は出さない
        # DB の行はもうない。次のログインの試みで未登録として Cognito のユーザーが消える。記録は消えているので、成功として返す
        log.warning("DB の退会は済んだが、Cognito のユーザーを消せませんでした（%s）。手で消す", type(e).__name__)
        return {"deleted_records": n, "login_deleted": False,
                "result": "退会しました。記録・住まいの登録・同意の記録は消しました。ログインのアカウントはいま消せませんでしたが、"
                          "次にログインしようとしたときに自動で消えます（呼び直したり、同意し直したりする必要はありません）。"
                          "claude.ai のコネクタは、ユーザーが設定から外す"}
    return {"deleted_records": n, "login_deleted": True,
            "result": "退会しました。記録・住まいの登録・同意の記録・ログインのアカウントを消しました。"
                      "claude.ai のコネクタは、ユーザーが設定から外す"}
