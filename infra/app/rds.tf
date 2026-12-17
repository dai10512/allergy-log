# RDS（Postgres）。プライベートのサブネットに置き、ECS のタスクからだけ繋げる。
# パスワードは RDS に作らせ、Secrets Manager に置く（manage_master_user_password。tfstate にも入らない）

resource "aws_db_subnet_group" "this" {
  name       = var.name
  subnet_ids = aws_subnet.private[*].id
}

resource "aws_db_parameter_group" "this" {
  name   = "${var.name}-pg${var.db_engine_version}"
  family = "postgres${var.db_engine_version}"

  # 暗号化していない接続を断る（タスクの側も PGSSLMODE=require）
  parameter {
    name  = "rds.force_ssl"
    value = "1"
    # AWS は pending-reboot と返すので、合わせておく（省くと毎回の plan に差分が出る）
    apply_method = "pending-reboot"
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_db_instance" "this" {
  identifier     = var.name
  engine         = "postgres"
  engine_version = var.db_engine_version
  instance_class = var.db_instance_class

  db_name                     = "allergy_log"
  username                    = "allergy"
  manage_master_user_password = true

  allocated_storage     = 20
  max_allocated_storage = 50
  storage_type          = "gp3"
  storage_encrypted     = true

  db_subnet_group_name   = aws_db_subnet_group.this.name
  parameter_group_name   = aws_db_parameter_group.this.name
  vpc_security_group_ids = [aws_security_group.db.id]
  publicly_accessible    = false
  multi_az               = false

  backup_retention_period    = 7
  backup_window              = "18:00-18:30" # 日本時間 3:00〜3:30
  maintenance_window         = "sun:19:00-sun:19:30"
  auto_minor_version_upgrade = true
  copy_tags_to_snapshot      = true

  # 健康の記録が入るので、消すときは必ずスナップショットを残す。消すにはまず deletion_protection を外す
  deletion_protection       = true
  skip_final_snapshot       = false
  final_snapshot_identifier = "${var.name}-final"
}
