# Checks the planned infrastructure with a fake Google provider. Nothing is created.
# tests/test_infra.py checks what is not here, such as keys and project-wide access.

mock_provider "google" {
  override_resource {
    target = google_service_account.api_runtime
    values = {
      email = "runtime@test"
      name  = "projects/test/serviceAccounts/runtime@test"
    }
  }
  override_resource {
    target = google_service_account.deployer
    values = {
      email = "deployer@test"
      name  = "projects/test/serviceAccounts/deployer@test"
    }
  }
}

variables {
  project_id           = "example-project"
  project_number       = 123456789012
  github_repository_id = 1234567890
}

run "federation_needs_every_condition" {
  assert {
    condition = toset(split(" && ", google_iam_workload_identity_pool_provider.github.attribute_condition)) == toset([
      "assertion.repository_id == \"1234567890\"",
      "assertion.ref == \"refs/heads/main\"",
      "assertion.environment == \"production\"",
      "assertion.workflow_ref.endsWith(\"/.github/workflows/deploy.yml@refs/heads/main\")",
    ])
    error_message = "The federation condition must hold exactly these four parts."
  }
  assert {
    condition     = !strcontains(google_iam_workload_identity_pool_provider.github.attribute_condition, "||")
    error_message = "The parts must all be needed."
  }
  assert {
    condition     = google_iam_workload_identity_pool_provider.github.oidc[0].issuer_uri == "https://token.actions.githubusercontent.com"
    error_message = "Only GitHub's own issuer may be trusted."
  }
  assert {
    condition     = google_iam_workload_identity_pool_provider.github.oidc[0].allowed_audiences == null
    error_message = "Keep the default audience, which names this provider only."
  }
  assert {
    condition = google_iam_workload_identity_pool_provider.github.attribute_mapping == tomap({
      "google.subject"          = "'repository:' + assertion.repository_id + ':run:' + assertion.run_id"
      "attribute.repository_id" = "assertion.repository_id"
    })
    error_message = "Names and sub can change, so nothing may depend on them."
  }
  assert {
    condition     = google_service_account_iam_member.github_is_deployer.member == "principalSet://iam.googleapis.com/projects/123456789012/locations/global/workloadIdentityPools/github/attribute.repository_id/1234567890"
    error_message = "Only this repository may act as the deployer."
  }
  assert {
    condition     = google_service_account_iam_member.github_is_deployer.role == "roles/iam.workloadIdentityUser" && google_service_account_iam_member.github_is_deployer.service_account_id == google_service_account.deployer.name
    error_message = "GitHub may use the deployer account only."
  }
}

run "only_the_runtime_reads_secrets" {
  assert {
    condition     = toset(keys(google_secret_manager_secret.api)) == toset(["api-database-url", "edge-hmac-key"])
    error_message = "There are exactly two secrets."
  }
  assert {
    condition     = toset(keys(google_secret_manager_secret_iam_member.api_runtime)) == toset(["api-database-url", "edge-hmac-key"])
    error_message = "Access is given for each secret, not for the project."
  }
  assert {
    condition     = alltrue([for item in google_secret_manager_secret_iam_member.api_runtime : item.member == "serviceAccount:runtime@test" && item.role == "roles/secretmanager.secretAccessor"])
    error_message = "Only api-runtime may read a secret, and it may do nothing else."
  }
}

run "the_registry_stays_small" {
  assert {
    condition     = one([for policy in google_artifact_registry_repository.images.cleanup_policies : policy.most_recent_versions[0].keep_count if policy.action == "KEEP"]) == 2
    error_message = "The two newest images are kept."
  }
  assert {
    condition     = one([for policy in google_artifact_registry_repository.images.cleanup_policies : policy.condition[0].tag_state if policy.action == "DELETE"]) == "ANY"
    error_message = "A keep policy alone deletes nothing."
  }
  assert {
    condition     = google_artifact_registry_repository.images.cleanup_policy_dry_run == false && google_artifact_registry_repository.images.location == "us-east1"
    error_message = "The cleanup must really run, in us-east1."
  }
  assert {
    condition     = google_artifact_registry_repository_iam_member.deployer.role == "roles/artifactregistry.writer" && google_artifact_registry_repository_iam_member.deployer.member == "serviceAccount:deployer@test"
    error_message = "The deployer may only write images."
  }
}

run "nothing_runs_until_it_is_enabled" {
  assert {
    condition     = length(google_cloud_run_v2_service.api) == 0 && length(google_cloud_run_v2_service_iam_member.public) == 0 && length(google_cloud_run_v2_service_iam_member.deployer) == 0
    error_message = "service_enabled is false, so there must be no service."
  }
}

run "enabling_needs_the_secret_versions" {
  command = plan
  variables {
    service_enabled = true
  }
  expect_failures = [google_cloud_run_v2_service.api]
}

run "secret_versions_are_numbers_from_1" {
  command = plan
  variables {
    database_url_version  = 0
    edge_hmac_key_version = 1.5
  }
  expect_failures = [var.database_url_version, var.edge_hmac_key_version]
}

run "the_service_is_small_and_pinned" {
  variables {
    service_enabled       = true
    database_url_version  = 3
    edge_hmac_key_version = 4
  }
  assert {
    condition     = google_cloud_run_v2_service.api[0].scaling[0].max_instance_count == 1 && google_cloud_run_v2_service.api[0].template[0].scaling[0].max_instance_count == 1
    error_message = "At most one instance, for the service and for each revision."
  }
  assert {
    condition     = google_cloud_run_v2_service.api[0].template[0].scaling[0].min_instance_count == 0
    error_message = "It must scale to zero."
  }
  assert {
    condition     = google_cloud_run_v2_service.api[0].template[0].containers[0].resources[0].limits == tomap({ cpu = "1", memory = "512Mi" })
    error_message = "1 CPU and 512 MB."
  }
  assert {
    condition     = google_cloud_run_v2_service.api[0].template[0].containers[0].resources[0].cpu_idle == true
    error_message = "Billing must be for requests only."
  }
  assert {
    condition     = google_cloud_run_v2_service.api[0].template[0].timeout == "30s" && google_cloud_run_v2_service.api[0].deletion_protection == true && google_cloud_run_v2_service.api[0].location == "us-east1"
    error_message = "30-second timeout, deletion protection, us-east1."
  }
  assert {
    condition     = google_cloud_run_v2_service.api[0].template[0].service_account == "runtime@test"
    error_message = "The service runs as api-runtime."
  }
  assert {
    condition = { for item in google_cloud_run_v2_service.api[0].template[0].containers[0].env : item.name => one([for source in item.value_source : "${source.secret_key_ref[0].secret}:${source.secret_key_ref[0].version}"]) } == {
      NIGHTSHIFT_API_ENVIRONMENT   = null
      NIGHTSHIFT_API_DATABASE_URL  = "api-database-url:3"
      NIGHTSHIFT_API_EDGE_HMAC_KEY = "edge-hmac-key:4"
    }
    error_message = "Secrets come from Secret Manager, each pinned to a number."
  }
  assert {
    condition     = google_cloud_run_v2_service_iam_member.public[0].member == "allUsers" && google_cloud_run_v2_service_iam_member.public[0].role == "roles/run.invoker" && google_cloud_run_v2_service_iam_member.public[0].name == "api"
    error_message = "Only the api service is public, and only for calls."
  }
  assert {
    condition     = google_cloud_run_v2_service_iam_member.deployer[0].member == "serviceAccount:deployer@test" && google_cloud_run_v2_service_iam_member.deployer[0].role == "roles/run.developer" && google_cloud_run_v2_service_iam_member.deployer[0].name == "api"
    error_message = "The deployer may change the api service only."
  }
  assert {
    condition     = google_service_account_iam_member.deployer_uses_runtime.role == "roles/iam.serviceAccountUser" && google_service_account_iam_member.deployer_uses_runtime.member == "serviceAccount:deployer@test" && google_service_account_iam_member.deployer_uses_runtime.service_account_id == google_service_account.api_runtime.name
    error_message = "The deployer may start services as api-runtime only."
  }
}

run "a_rotation_adds_the_previous_key" {
  variables {
    service_enabled                = true
    database_url_version           = 3
    edge_hmac_key_version          = 5
    edge_hmac_previous_key_version = 4
  }
  assert {
    condition = { for item in google_cloud_run_v2_service.api[0].template[0].containers[0].env : item.name => item.value_source[0].secret_key_ref[0].version if startswith(item.name, "NIGHTSHIFT_API_EDGE") } == {
      NIGHTSHIFT_API_EDGE_HMAC_KEY          = "5"
      NIGHTSHIFT_API_EDGE_HMAC_PREVIOUS_KEY = "4"
    }
    error_message = "Both keys are accepted during a rotation."
  }
}
