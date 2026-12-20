output "endpoint" {
  value = local.is_docdb ? aws_docdb_cluster.this[0].endpoint : aws_db_instance.this[0].address
}

output "port" {
  value = local.port
}

output "master_secret_arn" {
  description = "Segredo do usuário mestre (usado pelo Vault para gerar credenciais dinâmicas)"
  value       = aws_secretsmanager_secret.master.arn
}
