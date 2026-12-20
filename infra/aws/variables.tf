variable "region" {
  type    = string
  default = "sa-east-1"
}

variable "identifier" {
  type        = string
  description = "Nome da instância (gerado pelo DataForge: time-nome-ambiente)"
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,62}$", var.identifier))
    error_message = "identifier deve ser minúsculo, com hífens, até 63 caracteres."
  }
}

variable "engine" {
  type = string
  validation {
    condition     = contains(["mysql", "postgres", "mongodb"], var.engine)
    error_message = "engine deve ser mysql, postgres ou mongodb."
  }
}

variable "engine_version" {
  type = string
}

variable "instance_class" {
  type = string
}

variable "allocated_storage_gb" {
  type    = number
  default = 20
}

variable "multi_az" {
  type    = bool
  default = true
}

variable "backup_retention_days" {
  type = number
  validation {
    condition     = var.backup_retention_days >= 7 && var.backup_retention_days <= 35
    error_message = "prod exige retenção de backup entre 7 e 35 dias."
  }
}

variable "storage_encrypted" {
  type = bool
  validation {
    condition     = var.storage_encrypted
    error_message = "criptografia em repouso é obrigatória em prod."
  }
}

variable "deletion_protection" {
  type    = bool
  default = true
}

variable "vpc_id" {
  type    = string
  default = "vpc-00000000000000000"
}

variable "subnet_ids" {
  type    = list(string)
  default = ["subnet-00000000000000001", "subnet-00000000000000002"]
}

variable "allowed_cidrs" {
  type        = list(string)
  description = "Redes das aplicações (privadas). Nunca 0.0.0.0/0."
  default     = ["10.20.0.0/16"]
  validation {
    condition     = !contains(var.allowed_cidrs, "0.0.0.0/0")
    error_message = "acesso público ao banco não é permitido."
  }
}

variable "tags" {
  type    = map(string)
  default = {}
}
