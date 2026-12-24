#!/usr/bin/env bash
# Start an image as strictly as production does, and check it (SEC-21).
# Usage: check_image.sh api|worker IMAGE COMMIT
# Every setting below is fake. The image is never given a real one.
set -euo pipefail

fail() {
  echo "check_image: $*" >&2
  exit 1
}

[ $# -eq 3 ] || fail "usage: check_image.sh api|worker IMAGE COMMIT"
service="$1"
image="$2"
commit="$3"
database='postgresql://fake:fake@db.example.invalid/fake?sslmode=verify-full&sslrootcert=system'
case "$service" in
  api)
    memory=512m
    settings=(
      --env=NIGHTSHIFT_API_ENVIRONMENT=production
      --env="NIGHTSHIFT_API_DATABASE_URL=$database"
      --env="NIGHTSHIFT_API_EDGE_HMAC_KEY=$(printf 'ab%.0s' {1..32})"
    )
    ;;
  worker)
    memory=1g
    settings=(
      --env=NIGHTSHIFT_WORKER_ENVIRONMENT=production
      --env="NIGHTSHIFT_WORKER_DATABASE_URL=$database"
      --env=NIGHTSHIFT_WORKER_TASK_AUDIENCE=https://worker.example.invalid
      --env=NIGHTSHIFT_WORKER_TASK_ACCOUNT=tasks-invoker@fake.example.invalid
    )
    ;;
  *) fail "the service must be api or worker" ;;
esac
[[ "$commit" =~ ^[0-9a-f]{7,40}$ ]] || fail "the commit must be 7 to 40 hex characters"

max_bytes="${CHECK_IMAGE_MAX_BYTES:-200000000}"
tries="${CHECK_IMAGE_TRIES:-60}"
wait_s="${CHECK_IMAGE_WAIT_S:-0.5}"

user="$(docker image inspect --format '{{.Config.User}}' "$image")"
[[ "$user" =~ ^[1-9][0-9]*:[1-9][0-9]*$ ]] || fail "the user must be numeric and not root"

docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$image" |
  grep --fixed-strings --line-regexp --quiet "NIGHTSHIFT_GIT_COMMIT=$commit" ||
  fail "the image was not built from commit $commit"

container=""
finish() {
  local code=$?
  if [ -n "$container" ]; then
    [ "$code" -eq 0 ] || docker logs "$container" >&2 || true
    docker rm --force "$container" >/dev/null || true
  fi
}
trap finish EXIT

container="$(docker run --detach \
  --read-only \
  --cap-drop=ALL \
  --security-opt=no-new-privileges \
  --memory="$memory" \
  --publish=127.0.0.1::8080 \
  --env=PORT=8080 \
  "${settings[@]}" \
  "$image")"
address="$(docker port "$container" 8080/tcp)"

# status_of PATH [CURL OPTION...]: print the HTTP status, or 000 if nothing answers
status_of() {
  local path="$1"
  shift
  curl --silent --output /dev/null --max-time 5 --write-out '%{http_code}' \
    "$@" "http://$address$path" || true
}

# expect PATH STATUS [CURL OPTION...]
expect() {
  local found
  found="$(status_of "$1" "${@:3}")"
  [ "$found" = "$2" ] || fail "$1 answered $found instead of $2"
}

for ((i = 0; i < tries; i++)); do
  [ "$(status_of /health)" = 000 ] || break
  sleep "$wait_s"
done
expect /health 200
# Neither service does anything for a caller who can't prove who they are.
if [ "$service" = api ]; then
  expect /healthz 200
  expect /api/v1/status 401
else
  expect /internal/tasks/run 401 --request POST
fi

[ "$(docker exec "$container" id -u)" != 0 ] || fail "the process runs as root"
# The single quotes are meant: the shell inside the container reads the variable.
# shellcheck disable=SC2016
docker exec "$container" sh -c '[ -s "${SSL_CERT_FILE:?}" ]' ||
  fail "SSL_CERT_FILE is not set, or that file is missing"
docker exec "$container" sh -c '! command -v pip && ! command -v pip3 && ! command -v uv' ||
  fail "pip or uv is in the image"

bytes="$(docker save "$image" | gzip | wc -c)"
[ "$bytes" -le "$max_bytes" ] || fail "$bytes bytes compressed, larger than $max_bytes"
echo "check_image: passed, $bytes bytes compressed"
