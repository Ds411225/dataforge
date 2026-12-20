locals {
  is_docdb = var.engine == "mongodb"
  port     = var.engine == "mysql" ? 3306 : var.engine == "postgres" ? 5432 : 27017
  family   = var.engine == "mysql" ? "mysql8.4" : "postgres16"

  log_exports = {
    mysql    = ["error", "slowquery", "audit"]
    postgres = ["postgresql"]
  }
}

resource "aws_kms_key" "db" {
  description             = "DataForge ${var.identifier}"
  enable_key_rotation     = true
  deletion_window_in_days = 30
}

resource "aws_security_group" "db" {
  name_prefix = "${var.identifier}-"
  vpc_id      = var.vpc_id
  description = "Acesso ao banco ${var.identifier} somente das redes de aplicação"

  ingress {
    description = "clientes do banco"
    from_port   = local.port
    to_port     = local.port
    protocol    = "tcp"
    cidr_blocks = var.allowed_cidrs
  }

  lifecycle {
    create_before_destroy = true
  }
}

resource "random_password" "master" {
  length  = 32
  special = false
}

resource "aws_secretsmanager_secret" "master" {
  name_prefix = "dataforge/${var.identifier}/master-"
  kms_key_id  = aws_kms_key.db.arn
}

resource "aws_secretsmanager_secret_version" "master" {
  secret_id     = aws_secretsmanager_secret.master.id
  secret_string = jsonencode({ username = "dfadmin", password = random_password.master.result })
}

# ---------------------------------------------------------------- RDS (MySQL / PostgreSQL)
resource "aws_db_subnet_group" "this" {
  count      = local.is_docdb ? 0 : 1
  name       = var.identifier
  subnet_ids = var.subnet_ids
}

resource "aws_db_parameter_group" "this" {
  count  = local.is_docdb ? 0 : 1
  name   = var.identifier
  family = local.family

  dynamic "parameter" {
    for_each = var.engine == "postgres" ? { "rds.force_ssl" = "1", "log_min_duration_statement" = "500", "shared_preload_libraries" = "pg_stat_statements,pgaudit" } : { "require_secure_transport" = "ON", "slow_query_log" = "1", "long_query_time" = "0.5" }
    content {
      name         = parameter.key
      value        = parameter.value
      apply_method = "pending-reboot"
    }
  }
}

resource "aws_db_instance" "this" {
  count                               = local.is_docdb ? 0 : 1
  identifier                          = var.identifier
  engine                              = var.engine
  engine_version                      = var.engine_version
  instance_class                      = var.instance_class
  allocated_storage                   = var.allocated_storage_gb
  max_allocated_storage               = var.allocated_storage_gb * 4
  storage_type                        = "gp3"
  storage_encrypted                   = var.storage_encrypted
  kms_key_id                          = aws_kms_key.db.arn
  multi_az                            = var.multi_az
  db_subnet_group_name                = aws_db_subnet_group.this[0].name
  parameter_group_name                = aws_db_parameter_group.this[0].name
  vpc_security_group_ids              = [aws_security_group.db.id]
  publicly_accessible                 = false
  username                            = "dfadmin"
  password                            = random_password.master.result
  iam_database_authentication_enabled = true
  backup_retention_period             = var.backup_retention_days
  backup_window                       = "03:00-04:00"
  maintenance_window                  = "sun:04:30-sun:05:30"
  copy_tags_to_snapshot               = true
  deletion_protection                 = var.deletion_protection
  skip_final_snapshot                 = false
  final_snapshot_identifier           = "${var.identifier}-final"
  performance_insights_enabled        = true
  performance_insights_kms_key_id     = aws_kms_key.db.arn
  monitoring_interval                 = 60
  monitoring_role_arn                 = aws_iam_role.monitoring.arn
  auto_minor_version_upgrade          = true
  enabled_cloudwatch_logs_exports     = lookup(local.log_exports, var.engine, [])
}

# ---------------------------------------------------------------- DocumentDB (MongoDB)
resource "aws_docdb_subnet_group" "this" {
  count      = local.is_docdb ? 1 : 0
  name       = var.identifier
  subnet_ids = var.subnet_ids
}

resource "aws_docdb_cluster_parameter_group" "this" {
  count  = local.is_docdb ? 1 : 0
  name   = var.identifier
  family = "docdb5.0"

  parameter {
    name  = "tls"
    value = "enabled"
  }

  parameter {
    name  = "audit_logs"
    value = "enabled"
  }
}

resource "aws_docdb_cluster" "this" {
  count                           = local.is_docdb ? 1 : 0
  cluster_identifier              = var.identifier
  engine                          = "docdb"
  engine_version                  = "5.0.0"
  master_username                 = "dfadmin"
  master_password                 = random_password.master.result
  db_subnet_group_name            = aws_docdb_subnet_group.this[0].name
  db_cluster_parameter_group_name = aws_docdb_cluster_parameter_group.this[0].name
  vpc_security_group_ids          = [aws_security_group.db.id]
  storage_encrypted               = var.storage_encrypted
  kms_key_id                      = aws_kms_key.db.arn
  backup_retention_period         = var.backup_retention_days
  preferred_backup_window         = "03:00-04:00"
  deletion_protection             = var.deletion_protection
  skip_final_snapshot             = false
  final_snapshot_identifier       = "${var.identifier}-final"
  enabled_cloudwatch_logs_exports = ["audit", "profiler"]
}

resource "aws_docdb_cluster_instance" "this" {
  count              = local.is_docdb ? (var.multi_az ? 2 : 1) : 0
  identifier         = "${var.identifier}-${count.index}"
  cluster_identifier = aws_docdb_cluster.this[0].id
  instance_class     = var.instance_class
}

# ---------------------------------------------------------------- Enhanced Monitoring
data "aws_iam_policy_document" "monitoring_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["monitoring.rds.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "monitoring" {
  name_prefix        = "df-mon-"
  assume_role_policy = data.aws_iam_policy_document.monitoring_assume.json
}

resource "aws_iam_role_policy_attachment" "monitoring" {
  role       = aws_iam_role.monitoring.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonRDSEnhancedMonitoringRole"
}
