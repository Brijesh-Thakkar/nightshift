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
  override_resource {
    target = google_service_account.worker_runtime
    values = {
      email = "worker@test"
      name  = "projects/test/serviceAccounts/worker@test"
    }
  }
  override_resource {
    target = google_service_account.tasks_invoker
    values = {
      email = "tasks@test"
      name  = "projects/test/serviceAccounts/tasks@test"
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
    error_message = "The API has exactly two secrets."
  }
  assert {
    condition     = toset(keys(google_secret_manager_secret_iam_member.api_runtime)) == toset(["api-database-url", "edge-hmac-key"])
    error_message = "Access is given for each secret, not for the project."
  }
  assert {
    condition     = alltrue([for item in google_secret_manager_secret_iam_member.api_runtime : item.member == "serviceAccount:runtime@test" && item.role == "roles/secretmanager.secretAccessor"])
    error_message = "Only api-runtime may read the API's secrets, and it may do nothing else."
  }
  assert {
    condition     = toset(keys(google_secret_manager_secret.worker)) == toset(["worker-database-url", "llm-api-key"]) && toset(keys(google_secret_manager_secret_iam_member.worker_runtime)) == toset(["worker-database-url", "llm-api-key"])
    error_message = "The worker has exactly two secrets of its own. Six in all are free."
  }
  assert {
    condition     = alltrue([for item in google_secret_manager_secret_iam_member.worker_runtime : item.member == "serviceAccount:worker@test" && item.role == "roles/secretmanager.secretAccessor"])
    error_message = "Only worker-runtime may read the worker's secrets."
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
  assert {
    condition     = length(google_cloud_run_v2_service.worker) == 0 && length(google_cloud_run_v2_service_iam_member.tasks_call_worker) == 0 && length(google_cloud_run_v2_service_iam_member.deployer_updates_worker) == 0
    error_message = "worker_enabled is false, so there must be no worker."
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
    condition = { for item in google_cloud_run_v2_service.api[0].template[0].containers[0].env : item.name => try("${item.value_source[0].secret_key_ref[0].secret}:${item.value_source[0].secret_key_ref[0].version}", item.value) } == {
      NIGHTSHIFT_API_ENVIRONMENT          = "production"
      NIGHTSHIFT_API_DATABASE_URL         = "api-database-url:3"
      NIGHTSHIFT_API_EDGE_HMAC_KEY        = "edge-hmac-key:4"
      NIGHTSHIFT_API_LLM_REQUESTS_PER_DAY = "450"
      NIGHTSHIFT_API_LLM_FREE_TIER        = "true"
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

run "the_worker_needs_its_secret_versions" {
  command = plan
  variables {
    worker_enabled = true
  }
  expect_failures = [google_cloud_run_v2_service.worker]
}

run "the_worker_is_private_small_and_pinned" {
  variables {
    service_enabled             = true
    database_url_version        = 3
    edge_hmac_key_version       = 4
    worker_enabled              = true
    worker_database_url_version = 5
    llm_api_key_version         = 6
  }
  assert {
    condition     = google_cloud_run_v2_service.worker[0].ingress == "INGRESS_TRAFFIC_INTERNAL_ONLY"
    error_message = "Nothing outside the project may reach the worker."
  }
  assert {
    condition     = google_cloud_run_v2_service_iam_member.tasks_call_worker[0].member == "serviceAccount:tasks@test" && google_cloud_run_v2_service_iam_member.tasks_call_worker[0].role == "roles/run.invoker" && google_cloud_run_v2_service_iam_member.tasks_call_worker[0].name == "worker"
    error_message = "Only the queue's account may call the worker."
  }
  assert {
    condition     = google_cloud_run_v2_service_iam_member.deployer_updates_worker[0].member == "serviceAccount:deployer@test" && google_cloud_run_v2_service_iam_member.deployer_updates_worker[0].role == "roles/run.developer" && google_cloud_run_v2_service_iam_member.deployer_updates_worker[0].name == "worker"
    error_message = "The deployer may change the worker service only."
  }
  assert {
    condition     = google_cloud_run_v2_service.worker[0].scaling[0].max_instance_count == 1 && google_cloud_run_v2_service.worker[0].template[0].scaling[0].max_instance_count == 1 && google_cloud_run_v2_service.worker[0].template[0].scaling[0].min_instance_count == 0
    error_message = "At most one instance, and none without work."
  }
  assert {
    condition     = google_cloud_run_v2_service.worker[0].template[0].max_instance_request_concurrency == 1 && google_cloud_run_v2_service.worker[0].template[0].timeout == "600s"
    error_message = "One run at a time, for ten minutes at most."
  }
  assert {
    condition     = google_cloud_run_v2_service.worker[0].template[0].containers[0].resources[0].cpu_idle == true && google_cloud_run_v2_service.worker[0].template[0].containers[0].resources[0].limits == tomap({ cpu = "1", memory = "1Gi" })
    error_message = "1 CPU and 1 GB, paid only while a task runs."
  }
  assert {
    condition     = google_cloud_run_v2_service.worker[0].template[0].service_account == "worker@test" && google_cloud_run_v2_service.worker[0].deletion_protection == true && google_cloud_run_v2_service.worker[0].location == "us-east1"
    error_message = "It runs as worker-runtime, in us-east1."
  }
  assert {
    condition = { for item in google_cloud_run_v2_service.worker[0].template[0].containers[0].env : item.name => try("${item.value_source[0].secret_key_ref[0].secret}:${item.value_source[0].secret_key_ref[0].version}", item.value) } == {
      NIGHTSHIFT_WORKER_ENVIRONMENT             = "production"
      NIGHTSHIFT_WORKER_DATABASE_URL            = "worker-database-url:5"
      NIGHTSHIFT_WORKER_TASK_AUDIENCE           = "https://worker-123456789012.us-east1.run.app"
      NIGHTSHIFT_WORKER_TASK_ACCOUNT            = "tasks@test"
      NIGHTSHIFT_WORKER_LLM_REQUESTS_PER_MINUTE = "10"
      NIGHTSHIFT_WORKER_LLM_TOKENS_PER_MINUTE   = "200000"
      GEMINI_API_KEY                            = "llm-api-key:6"
    }
    error_message = "The worker gets its own settings, and never the edge's key."
  }
  assert {
    condition = { for item in google_cloud_run_v2_service.api[0].template[0].containers[0].env : item.name => item.value if contains(["NIGHTSHIFT_API_TASK_QUEUE", "NIGHTSHIFT_API_WORKER_URL", "NIGHTSHIFT_API_TASK_ACCOUNT"], item.name) } == {
      NIGHTSHIFT_API_TASK_QUEUE   = "projects/example-project/locations/us-east1/queues/runs"
      NIGHTSHIFT_API_WORKER_URL   = "https://worker-123456789012.us-east1.run.app"
      NIGHTSHIFT_API_TASK_ACCOUNT = "tasks@test"
    }
    error_message = "The API must send runs to this queue and this worker."
  }
}

run "the_queue_is_slow_and_gives_up" {
  assert {
    condition     = google_cloud_tasks_queue.runs.rate_limits[0].max_concurrent_dispatches == 1 && google_cloud_tasks_queue.runs.retry_config[0].max_attempts == 3
    error_message = "One run at a time, and three tries."
  }
  assert {
    condition     = tonumber(trimsuffix(google_cloud_tasks_queue.runs.retry_config[0].min_backoff, "s")) > 60
    error_message = "A try must wait until a dead worker's lease has ended."
  }
  assert {
    condition     = google_cloud_tasks_queue_iam_member.api_adds_runs.role == "roles/cloudtasks.enqueuer" && google_cloud_tasks_queue_iam_member.api_adds_runs.member == "serviceAccount:runtime@test" && google_cloud_tasks_queue_iam_member.api_adds_runs.name == "runs"
    error_message = "The API may only add tasks, and only to this queue."
  }
  assert {
    condition     = toset([for item in [google_service_account_iam_member.api_uses_tasks_invoker, google_service_account_iam_member.queue_uses_tasks_invoker] : "${item.service_account_id} ${item.role} ${item.member}"]) == toset(["projects/test/serviceAccounts/tasks@test roles/iam.serviceAccountUser serviceAccount:runtime@test", "projects/test/serviceAccounts/tasks@test roles/iam.serviceAccountUser serviceAccount:service-123456789012@gcp-sa-cloudtasks.iam.gserviceaccount.com"])
    error_message = "Only the API and the queue may use the account that calls the worker."
  }
  assert {
    condition     = google_service_account_iam_member.deployer_uses_worker_runtime.service_account_id == google_service_account.worker_runtime.name && google_service_account_iam_member.deployer_uses_worker_runtime.role == "roles/iam.serviceAccountUser" && google_service_account_iam_member.deployer_uses_worker_runtime.member == "serviceAccount:deployer@test"
    error_message = "The deployer may start the worker as worker-runtime only."
  }
}
