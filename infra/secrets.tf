# Only the containers. `make prod-db` and `make prod-edge-key` add the values, so no
# value is ever in this code or in the state file (SEC-07).
resource "google_secret_manager_secret" "api" {
  for_each  = toset(["api-database-url", "edge-hmac-key"])
  secret_id = each.key
  replication {
    auto {}
  }
  depends_on = [google_project_service.needed]
}

resource "google_secret_manager_secret_iam_member" "api_runtime" {
  for_each  = google_secret_manager_secret.api
  secret_id = each.value.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.api_runtime.email}"
}
