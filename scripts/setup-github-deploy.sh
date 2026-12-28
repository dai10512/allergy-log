#!/bin/sh
# 自動の配信（.github/workflows/deploy.yml）の、最初の1回だけの準備。Mac で、リポジトリの根から打つ：
#
#   sh scripts/setup-github-deploy.sh
#
# すること：AWS にログイン → GitHub 用の IAM ロールを作る → その ARN を GitHub の変数に入れる → 今の main を本番に出す
# 何度打っても同じ結果になる。長く使う AWS の鍵は作らない。
set -eu
cd "$(dirname "$0")/.."

repo=dai10512/allergy-log
name=allergy-log
stack=$name-github-deploy
issuer=token.actions.githubusercontent.com

# プロファイルとリージョンは infra/app/terraform.tfvars から読む（環境変数があれば、そちら）
tfvar() {
  sed -n "s/^[[:space:]]*$1[[:space:]]*=[[:space:]]*\"\([^\"]*\)\".*/\1/p" infra/app/terraform.tfvars
}
AWS_PROFILE=${AWS_PROFILE:-$(tfvar aws_profile)}
AWS_REGION=${AWS_REGION:-$(tfvar aws_region)}
export AWS_PROFILE AWS_REGION
export AWS_PAGER=""

echo "1/5 ログインを確かめます（AWS のプロファイル: ${AWS_PROFILE}）"
gh auth status >/dev/null || { echo "先に gh auth login を打ってください"; exit 1; }
aws sts get-caller-identity >/dev/null 2>&1 || aws sso login

# 違うアカウントに作らないように、本番のサービスがあることを確かめる
status=$(aws ecs describe-services --cluster "$name" --services "$name-mcp" --query 'services[0].status' --output text)
if [ "$status" != ACTIVE ]; then
  echo "このアカウントに $name の本番がありません（プロファイルを確かめてください）。何も変えていません"
  exit 1
fi

echo "2/5 GitHub の OIDC プロバイダーを確かめます（アカウントに1つ。ほかのアプリと共用）"
provider=$(aws iam list-open-id-connect-providers \
  --query "OpenIDConnectProviderList[?ends_with(Arn, '/$issuer')].Arn" --output text)
if [ -z "$provider" ]; then
  aws iam create-open-id-connect-provider --url "https://$issuer" --client-id-list sts.amazonaws.com >/dev/null
  echo "  作りました"
else
  echo "  もうあるので、そのまま使います"
fi

echo "3/5 IAM ロールを作ります（${stack}）"
subject=$(gh api "repos/$repo/actions/oidc/customization/sub" --jq '.sub_claim_prefix // empty')
set --
if [ -n "$subject" ]; then
  set -- --parameter-overrides "Repository=${subject#repo:}"
fi
aws cloudformation deploy --stack-name "$stack" --template-file infra/github-deploy-role.yaml \
  --capabilities CAPABILITY_NAMED_IAM --no-fail-on-empty-changeset "$@"

echo "4/5 ロールの ARN を、GitHub の変数に入れます"
arn=$(aws cloudformation describe-stacks --stack-name "$stack" \
  --query "Stacks[0].Outputs[?OutputKey=='RoleArn'].OutputValue" --output text)
gh variable set AWS_REGION --repo "$repo" --body "$AWS_REGION"
gh variable set AWS_ROLE_ARN --repo "$repo" --body "$arn"

echo "5/5 今の main を本番に出します"
gh workflow run deploy.yml --repo "$repo" --ref main
echo "準備ができました。これからは main にマージするたびに、自動で本番に出ます"
echo "様子を見る：gh run list --repo $repo --workflow deploy.yml"
