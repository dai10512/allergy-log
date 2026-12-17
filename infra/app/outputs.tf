output "mcp_url" {
  description = "claude.ai のカスタムコネクタに入れる URL（MCP_PUBLIC_URL と同じ）"
  value       = local.public_url
}

output "ecr_repository_url" {
  description = "イメージを push する先"
  value       = aws_ecr_repository.this.repository_url
}

output "cluster_name" {
  value = aws_ecs_cluster.this.name
}

output "job_task_definition" {
  description = "1回きりのタスク（db_init・daily）の定義（aws ecs run-task の --task-definition）"
  value       = aws_ecs_task_definition.job.family
}

output "run_task_network" {
  description = "aws ecs run-task の --network-configuration"
  value       = "awsvpcConfiguration={subnets=[${join(",", aws_subnet.public[*].id)}],securityGroups=[${aws_security_group.app.id}],assignPublicIp=ENABLED}"
}

output "log_group" {
  value = aws_cloudwatch_log_group.this.name
}

output "db_endpoint" {
  description = "RDS の場所（VPC の中からだけ繋がる）"
  value       = aws_db_instance.this.address
}
