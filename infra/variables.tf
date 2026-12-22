variable "project_id" {
  description = "The Google Cloud project ID."
  type        = string
  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{4,28}[a-z0-9]$", var.project_id))
    error_message = "This is not a project ID."
  }
}

variable "project_number" {
  description = "The Google Cloud project number."
  type        = number
  validation {
    condition     = var.project_number > 0 && floor(var.project_number) == var.project_number
    error_message = "The project number is a whole number."
  }
}

variable "github_repository_id" {
  description = "The numeric ID of the GitHub repository. Unlike its name, it never changes."
  type        = number
  validation {
    condition     = var.github_repository_id > 0 && floor(var.github_repository_id) == var.github_repository_id
    error_message = "The repository ID is a whole number."
  }
}

variable "region" {
  description = "Where everything runs. It is close to the database."
  type        = string
  default     = "us-east1"
}

variable "service_enabled" {
  description = "Create the api service. Both secrets need a version first."
  type        = bool
  default     = false
}

# These are version numbers, never secret values. "latest" is not accepted, because
# then a new version could reach the service without anyone choosing it.
variable "database_url_version" {
  description = "The version of api-database-url to use."
  type        = number
  default     = null
  validation {
    condition     = var.database_url_version == null ? true : var.database_url_version >= 1 && floor(var.database_url_version) == var.database_url_version
    error_message = "A secret version is a whole number from 1."
  }
}

variable "edge_hmac_key_version" {
  description = "The version of edge-hmac-key to use."
  type        = number
  default     = null
  validation {
    condition     = var.edge_hmac_key_version == null ? true : var.edge_hmac_key_version >= 1 && floor(var.edge_hmac_key_version) == var.edge_hmac_key_version
    error_message = "A secret version is a whole number from 1."
  }
}

variable "edge_hmac_previous_key_version" {
  description = "The old version of edge-hmac-key. Set it only during a rotation."
  type        = number
  default     = null
  validation {
    condition     = var.edge_hmac_previous_key_version == null ? true : var.edge_hmac_previous_key_version >= 1 && floor(var.edge_hmac_previous_key_version) == var.edge_hmac_previous_key_version
    error_message = "A secret version is a whole number from 1."
  }
}
