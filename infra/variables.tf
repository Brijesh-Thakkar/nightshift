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

variable "worker_enabled" {
  description = "Create the worker service, and let the API start runs. Its secrets need a version first."
  type        = bool
  default     = false
}

variable "worker_database_url_version" {
  description = "The version of worker-database-url to use."
  type        = number
  default     = null
  validation {
    condition     = var.worker_database_url_version == null ? true : var.worker_database_url_version >= 1 && floor(var.worker_database_url_version) == var.worker_database_url_version
    error_message = "A secret version is a whole number from 1."
  }
}

variable "llm_api_key_version" {
  description = "The version of llm-api-key to use."
  type        = number
  default     = null
  validation {
    condition     = var.llm_api_key_version == null ? true : var.llm_api_key_version >= 1 && floor(var.llm_api_key_version) == var.llm_api_key_version
    error_message = "A secret version is a whole number from 1."
  }
}

# What the LLM provider allows the whole project. Google shows the real numbers only in
# AI Studio, so the defaults stay below what is reported for the free tier.

variable "llm_requests_per_minute" {
  description = "Requests to the model in a minute, for all runs together."
  type        = number
  default     = 10
  validation {
    condition     = var.llm_requests_per_minute >= 1 && floor(var.llm_requests_per_minute) == var.llm_requests_per_minute
    error_message = "This is a whole number from 1."
  }
}

variable "llm_tokens_per_minute" {
  description = "Input tokens in a minute. One prompt can have 90,000."
  type        = number
  default     = 200000
  validation {
    condition     = var.llm_tokens_per_minute >= 90000 && floor(var.llm_tokens_per_minute) == var.llm_tokens_per_minute
    error_message = "This is a whole number from 90000."
  }
}

variable "llm_requests_per_day" {
  description = "Requests to the model in a day, which begins at midnight in California."
  type        = number
  default     = 450
  validation {
    condition     = var.llm_requests_per_day >= 0 && floor(var.llm_requests_per_day) == var.llm_requests_per_day
    error_message = "This is a whole number from 0."
  }
}

variable "llm_free_tier" {
  description = "Tell visitors that Google may use the text. False only with a paid key."
  type        = bool
  default     = true
}
