terraform {
  required_version = "~> 1.13.11"

  # The bucket is given to `tofu init`, so no account name is in the repository.
  # infra/bootstrap.sh creates it. docs/runbooks/go-live.md has the command.
  backend "gcs" {
    prefix = "nightshift"
  }

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "8.12.0"
    }
  }
}
