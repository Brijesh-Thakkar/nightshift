locals {
  # Environment variable => secret and version. A missing version leaves it out.
  secret_settings = {
    for name, item in {
      NIGHTSHIFT_API_DATABASE_URL           = { secret = "api-database-url", version = var.database_url_version }
      NIGHTSHIFT_API_EDGE_HMAC_KEY          = { secret = "edge-hmac-key", version = var.edge_hmac_key_version }
      NIGHTSHIFT_API_EDGE_HMAC_PREVIOUS_KEY = { secret = "edge-hmac-key", version = var.edge_hmac_previous_key_version }
    } : name => item if item.version != null
  }
}

resource "google_cloud_run_v2_service" "api" {
  count               = var.service_enabled ? 1 : 0
  name                = "api"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = true

  # This limit is for all revisions together. The one below is for each revision.
  scaling {
    min_instance_count = 0
    max_instance_count = 1
  }

  template {
    service_account = google_service_account.api_runtime.email
    timeout         = "30s"
    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }
    containers {
      # Google's example, only until the first deploy.
      image = "us-docker.pkg.dev/cloudrun/container/hello"
      resources {
        limits            = { cpu = "1", memory = "512Mi" }
        cpu_idle          = true # Pay only while a request runs.
        startup_cpu_boost = false
      }
      env {
        name  = "NIGHTSHIFT_API_ENVIRONMENT"
        value = "production"
      }
      dynamic "env" {
        for_each = local.secret_settings
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.api[env.value.secret].secret_id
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
      condition     = var.database_url_version != null && var.edge_hmac_key_version != null
      error_message = "Set database_url_version and edge_hmac_key_version before service_enabled."
    }
  }

  depends_on = [google_secret_manager_secret_iam_member.api_runtime]
}

# Anyone may call it, because the edge Worker has no Google account. The API itself
# refuses every request that the Worker did not sign (SEC-05).
resource "google_cloud_run_v2_service_iam_member" "public" {
  count    = var.service_enabled ? 1 : 0
  location = google_cloud_run_v2_service.api[0].location
  name     = google_cloud_run_v2_service.api[0].name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

resource "google_cloud_run_v2_service_iam_member" "deployer" {
  count    = var.service_enabled ? 1 : 0
  location = google_cloud_run_v2_service.api[0].location
  name     = google_cloud_run_v2_service.api[0].name
  role     = "roles/run.developer"
  member   = "serviceAccount:${google_service_account.deployer.email}"
}
