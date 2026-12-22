# The API runs as this account. It can read two secrets and nothing else (SEC-07).
resource "google_service_account" "api_runtime" {
  account_id   = "api-runtime"
  display_name = "Runs the api service"
  depends_on   = [google_project_service.needed]
}

# The deploy workflow acts as this account. It can't read any secret.
resource "google_service_account" "deployer" {
  account_id   = "deployer"
  display_name = "Deploys the api service from GitHub"
  depends_on   = [google_project_service.needed]
}

# GitHub signs in with a short-lived token instead of a stored key (SEC-08).
resource "google_iam_workload_identity_pool" "github" {
  workload_identity_pool_id = "github"
  display_name              = "GitHub Actions"
  depends_on                = [google_project_service.needed]
}

resource "google_iam_workload_identity_pool_provider" "github" {
  workload_identity_pool_id          = google_iam_workload_identity_pool.github.workload_identity_pool_id
  workload_identity_pool_provider_id = "github"
  display_name                       = "GitHub Actions"

  # Google's audit log shows the subject, so it names the run. The token's own "sub"
  # is not used: its format depends on when the repository was created.
  attribute_mapping = {
    "google.subject"          = "'repository:' + assertion.repository_id + ':run:' + assertion.run_id"
    "attribute.repository_id" = "assertion.repository_id"
  }

  # All four must match (SEC-26). "production" is the GitHub environment that needs
  # an approval.
  attribute_condition = join(" && ", [
    "assertion.repository_id == \"${var.github_repository_id}\"",
    "assertion.ref == \"refs/heads/main\"",
    "assertion.environment == \"production\"",
    "assertion.workflow_ref.endsWith(\"/.github/workflows/deploy.yml@refs/heads/main\")",
  ])

  oidc {
    issuer_uri = "https://token.actions.githubusercontent.com"
  }
}

resource "google_service_account_iam_member" "github_is_deployer" {
  service_account_id = google_service_account.deployer.name
  role               = "roles/iam.workloadIdentityUser"
  member             = "principalSet://iam.googleapis.com/projects/${var.project_number}/locations/global/workloadIdentityPools/${google_iam_workload_identity_pool.github.workload_identity_pool_id}/attribute.repository_id/${var.github_repository_id}"
}

# Cloud Run asks for this when a service runs as another account.
resource "google_service_account_iam_member" "deployer_uses_runtime" {
  service_account_id = google_service_account.api_runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.deployer.email}"
}

resource "google_artifact_registry_repository_iam_member" "deployer" {
  location   = google_artifact_registry_repository.images.location
  repository = google_artifact_registry_repository.images.name
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.deployer.email}"
}
