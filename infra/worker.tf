# The agent worker (PRD 4.2). Only the task queue can call it, and it can change nothing
# but its own runs in the database.

locals {
  # Google keeps this address for a service, so it is known before the service exists.
  # The worker accepts only tokens that were made for it.
  worker_url = "https://worker-${var.project_number}.${var.region}.run.app"

  worker_secret_settings = {
    NIGHTSHIFT_WORKER_DATABASE_URL = { secret = "worker-database-url", version = var.worker_database_url_version }
    GEMINI_API_KEY                 = { secret = "llm-api-key", version = var.llm_api_key_version }
  }
}

# It can read its own two secrets. It can't read the API's, so it can't sign as the edge.
resource "google_service_account" "worker_runtime" {
  account_id   = "worker-runtime"
  display_name = "Runs the worker service"
  depends_on   = [google_project_service.needed]
}

# The name inside each task's token. It may call the worker and nothing else.
resource "google_service_account" "tasks_invoker" {
  account_id   = "tasks-invoker"
  display_name = "Calls the worker from the task queue"
  depends_on   = [google_project_service.needed]
}

resource "google_secret_manager_secret" "worker" {
  for_each  = toset(["worker-database-url", "llm-api-key"])
  secret_id = each.key
  replication {
    auto {}
  }
  depends_on = [google_project_service.needed]
}

resource "google_secret_manager_secret_iam_member" "worker_runtime" {
  for_each  = google_secret_manager_secret.worker
  secret_id = each.value.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.worker_runtime.email}"
}

resource "google_cloud_run_v2_service" "worker" {
  count               = var.worker_enabled ? 1 : 0
  name                = "worker"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_INTERNAL_ONLY" # Cloud Tasks counts as internal.
  deletion_protection = true

  scaling {
    min_instance_count = 0
    max_instance_count = 1
  }

  template {
    service_account = google_service_account.worker_runtime.email
    # A run stops itself after five minutes, and an attempt after nine.
    timeout                          = "600s"
    max_instance_request_concurrency = 1
    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }
    containers {
      # Google's example, only until the first deploy.
      image = "us-docker.pkg.dev/cloudrun/container/hello"
      resources {
        limits            = { cpu = "1", memory = "1Gi" }
        cpu_idle          = true # Pay only while a task runs.
        startup_cpu_boost = false
      }
      dynamic "env" {
        for_each = {
          NIGHTSHIFT_WORKER_ENVIRONMENT             = "production"
          NIGHTSHIFT_WORKER_TASK_AUDIENCE           = local.worker_url
          NIGHTSHIFT_WORKER_TASK_ACCOUNT            = google_service_account.tasks_invoker.email
          NIGHTSHIFT_WORKER_LLM_REQUESTS_PER_MINUTE = tostring(var.llm_requests_per_minute)
          NIGHTSHIFT_WORKER_LLM_TOKENS_PER_MINUTE   = tostring(var.llm_tokens_per_minute)
        }
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = local.worker_secret_settings
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.worker[env.value.secret].secret_id
              version = tostring(env.value.version)
            }
          }
        }
      }
    }
  }

  lifecycle {
    # The deploy workflow owns these.
    ignore_changes = [
      client,
      client_version,
      template[0].containers[0].image,
      traffic,
    ]
    precondition {
      condition     = var.worker_database_url_version != null && var.llm_api_key_version != null
      error_message = "Set worker_database_url_version and llm_api_key_version before worker_enabled."
    }
  }

  depends_on = [google_secret_manager_secret_iam_member.worker_runtime]
}

resource "google_cloud_run_v2_service_iam_member" "tasks_call_worker" {
  count    = var.worker_enabled ? 1 : 0
  location = google_cloud_run_v2_service.worker[0].location
  name     = google_cloud_run_v2_service.worker[0].name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.tasks_invoker.email}"
}

resource "google_cloud_run_v2_service_iam_member" "deployer_updates_worker" {
  count    = var.worker_enabled ? 1 : 0
  location = google_cloud_run_v2_service.worker[0].location
  name     = google_cloud_run_v2_service.worker[0].name
  role     = "roles/run.developer"
  member   = "serviceAccount:${google_service_account.deployer.email}"
}

resource "google_service_account_iam_member" "deployer_uses_worker_runtime" {
  service_account_id = google_service_account.worker_runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.deployer.email}"
}

resource "google_cloud_tasks_queue" "runs" {
  name     = "runs"
  location = var.region
  rate_limits {
    max_concurrent_dispatches = 1
    max_dispatches_per_second = 1
  }
  retry_config {
    max_attempts = 3
    # A dead worker's lease lasts 60 seconds. An earlier try would find it still held.
    min_backoff   = "70s"
    max_backoff   = "300s"
    max_doublings = 2
  }
  depends_on = [google_project_service.needed]
}

resource "google_cloud_tasks_queue_iam_member" "api_adds_runs" {
  location = google_cloud_tasks_queue.runs.location
  name     = google_cloud_tasks_queue.runs.name
  role     = "roles/cloudtasks.enqueuer"
  member   = "serviceAccount:${google_service_account.api_runtime.email}"
}

# Google asks for this of whoever adds a task that carries this account's token.
resource "google_service_account_iam_member" "api_uses_tasks_invoker" {
  service_account_id = google_service_account.tasks_invoker.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.api_runtime.email}"
}

# And of Google's own agent, which makes the token when it delivers the task.
resource "google_service_account_iam_member" "queue_uses_tasks_invoker" {
  service_account_id = google_service_account.tasks_invoker.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:service-${var.project_number}@gcp-sa-cloudtasks.iam.gserviceaccount.com"
  depends_on         = [google_project_service.needed]
}
