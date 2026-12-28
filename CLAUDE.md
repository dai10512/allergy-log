# allergy-log（個人用）

## PR とマージ

- 個人用のリポジトリで、ユーザーは GitHub を見ない（2026-12-17 にユーザーが決定）
- PR はセルフレビューが通ったら、聞かずにマージしてよい（`gh pr merge --merge`）。マージ済みのブランチは消さない
- 重ねた PR は、土台から順にマージし、次の PR の土台を main に替えてからマージする
- main にマージすると、GitHub Actions がテストのあとに本番（AWS）へ出す（`infra/app/README.md` の「本番に出す」）。`db/init` に足した SQL も、このとき本番の DB に流れる

## 引き続き確かめること

- AWS への変更（手で打つ `terraform apply`、リソースやアカウントの作成）は、実行の前に確かめる
- `infra/app` は、`main` に push すると自動で `terraform apply` される（2026-12-28 にユーザーが決定。消す・作り直すものがあれば止まる）
- `.env`・`terraform.tfvars`・`private.auto.tfvars`・tfstate はコミットしない
