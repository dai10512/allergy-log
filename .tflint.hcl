# infra/ の Terraform の書き間違いを拾う（validate では見つからない、存在しない型・古い書き方など）
#   tflint --init
#   tflint --chdir=infra/app --config=$PWD/.tflint.hcl
#   tflint --chdir=infra/cognito --config=$PWD/.tflint.hcl
plugin "terraform" {
  enabled = true
  preset  = "recommended"
}

plugin "aws" {
  enabled = true
  version = "0.50.0"
  source  = "github.com/terraform-linters/tflint-ruleset-aws"
}
