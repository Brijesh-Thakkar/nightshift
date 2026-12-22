#!/usr/bin/env bash
# Create the private bucket that holds the OpenTofu state. Run it in Cloud Shell:
#   infra/bootstrap.sh PROJECT_ID
# It is safe to run again. It never deletes anything.
set -euo pipefail

LOCATION="us-east1"

fail() {
  echo "bootstrap: $*" >&2
  exit 1
}

[ $# -eq 1 ] || fail "usage: bootstrap.sh PROJECT_ID"
project="$1"
[[ "$project" =~ ^[a-z][a-z0-9-]{4,28}[a-z0-9]$ ]] || fail "this is not a project ID: $project"
bucket="$project-tofu-state"

gcloud services enable serviceusage.googleapis.com cloudresourcemanager.googleapis.com \
  storage.googleapis.com --project="$project"

found="$(gcloud storage buckets list --project="$project" \
  --filter="name=$bucket" --format='value(name)')"
if [ -z "$found" ]; then
  gcloud storage buckets create "gs://$bucket" \
    --project="$project" \
    --location="$LOCATION" \
    --public-access-prevention \
    --uniform-bucket-level-access
fi

# A bucket can't be moved, so a wrong location needs a person.
location="$(gcloud storage buckets describe "gs://$bucket" --format='value(location)')"
[ "${location,,}" = "$LOCATION" ] || fail "gs://$bucket is in $location, not in $LOCATION"

# Set again each time, in case somebody changed them. Old versions of the state make
# a mistake recoverable.
gcloud storage buckets update "gs://$bucket" \
  --versioning \
  --public-access-prevention \
  --uniform-bucket-level-access

echo "The state bucket is ready. Next:"
echo "  tofu -chdir=infra init -backend-config=bucket=$bucket"
