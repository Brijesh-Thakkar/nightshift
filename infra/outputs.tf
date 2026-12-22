# None of these is secret. docs/runbooks/go-live.md says where each one goes.
output "sign_in_provider" {
  description = "The GitHub variable GCP_SIGN_IN_PROVIDER."
  value       = google_iam_workload_identity_pool_provider.github.name
}

output "deployer" {
  description = "The account that the workflow acts as."
  value       = google_service_account.deployer.email
}

output "image_repository" {
  description = "Where the workflow pushes images."
  value       = "${google_artifact_registry_repository.images.location}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}

output "service_url" {
  description = "API_ORIGIN in apps/edge/wrangler.jsonc. Null until service_enabled is true."
  value       = one(google_cloud_run_v2_service.api[*].uri)
}
