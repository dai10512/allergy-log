#!/bin/sh
# AWS の設定（infra/app）の自動の apply の、最初の1回だけの準備。Mac で、リポジトリの根から打つ：
#
#   AWS_PROFILE=<プロファイル> sh scripts/setup-github-terraform.sh
#
# すること：台帳（tfstate）の S3 と GitHub 用の IAM ロールを作る → 公開しない変数を S3 に置く → GitHub の変数に入れる
# 先に scripts/setup-github-deploy.sh（OIDC プロバイダーを作る）を済ませておく。何度打っても同じ結果になる。
# 台帳を S3 に移すのは、このあと手で打つ（infra/app/README.md の「AWS の設定を変える」）。
set -eu
cd "$(dirname "$0")/.."
: "${AWS_PROFILE:?AWS_PROFILE を入れてください}"
AWS_REGION=${AWS_REGION:-ap-northeast-1}
export AWS_PROFILE AWS_REGION
export AWS_PAGER=""

repo=dai10512/allergy-log
name=allergy-log
stack=$name-github-terraform
private=infra/app/private.auto.tfvars
[ -f "$private" ] || { echo "$private がありません（ひな形：infra/app/private.auto.tfvars.example）"; exit 1; }

status=$(aws ecs describe-services --cluster "$name" --services "$name-mcp" --query 'services[0].status' --output text)
[ "$status" = ACTIVE ] || { echo "このアカウントに $name の本番がありません。何も変えていません"; exit 1; }

echo "1/3 S3 と IAM ロールを作ります（${stack}）"
subject=$(gh api "repos/$repo/actions/oidc/customization/sub" --jq '.sub_claim_prefix // empty')
set --
if [ -n "$subject" ]; then
  set -- --parameter-overrides "Repository=${subject#repo:}"
fi
aws cloudformation deploy --stack-name "$stack" --template-file infra/github-terraform.yaml \
  --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset "$@"
output() {
  aws cloudformation describe-stacks --stack-name "$stack" \
    --query "Stacks[0].Outputs[?OutputKey=='$1'].OutputValue" --output text
}
bucket=$(output StateBucket)
arn=$(output RoleArn)

echo "2/3 公開しない変数を S3 に置きます"
aws s3 cp "$private" "s3://$bucket/app/private.auto.tfvars" --only-show-errors

echo "3/3 GitHub の変数に入れます"
gh variable set TF_STATE_BUCKET --repo "$repo" --body "$bucket"
gh variable set AWS_TERRAFORM_ROLE_ARN --repo "$repo" --body "$arn"
echo "できました"
