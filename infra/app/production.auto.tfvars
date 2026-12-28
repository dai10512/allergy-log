# 本番の設定のうち、公開してよいもの（git に入れる）。main に push すると、自動で AWS に反映される。
# 公開しない値（Cognito の ID・通知先のメール）は private.auto.tfvars（git に入れない。正本は S3）
aws_region = "ap-northeast-1"

# 傾向の分析に使う Claude。日本の中だけで動く jp.anthropic.claude- のものなら何でもよい。
# 5.5 の世代は、AWS がこのアカウントに開けていない（2026-12-28。「not available for this account」）
bedrock_model_id = "jp.anthropic.claude-sonnet-4-6"
