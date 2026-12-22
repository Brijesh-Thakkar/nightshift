#!/usr/bin/env bash
# Scan an image with the pinned Trivy. It fails on a HIGH or CRITICAL vulnerability
# that has a fix. Usage: scan_image.sh IMAGE
set -euo pipefail

TRIVY_VERSION="0.77.0"
TRIVY_URL="https://github.com/aquasecurity/trivy/releases/download/v0.77.0/trivy_0.77.0_Linux-64bit.tar.gz"
TRIVY_SHA256="c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6"

fail() {
  echo "scan_image: $*" >&2
  exit 1
}

[ $# -eq 1 ] || fail "usage: scan_image.sh IMAGE"
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
bin="${TRIVY_DIR:-$root/.tools/bin}"

if ! { [ -x "$bin/trivy" ] && "$bin/trivy" --version | grep -qF "Version: $TRIVY_VERSION"; }; then
  mkdir -p "$bin"
  work="$(mktemp -d "$bin/trivy.XXXXXX")"
  trap 'rm -rf -- "$work"' EXIT
  curl --fail --silent --show-error --location \
    --proto '=https' --proto-redir '=https' --tlsv1.2 \
    --retry 3 --output "$work/trivy.tar.gz" "$TRIVY_URL" || fail "download failed: $TRIVY_URL"
  echo "$TRIVY_SHA256  $work/trivy.tar.gz" | sha256sum --check --status ||
    fail "SHA-256 mismatch, Trivy was not installed"
  tar -xzf "$work/trivy.tar.gz" -C "$work" --no-same-owner trivy
  chmod 755 "$work/trivy"
  mv -f -- "$work/trivy" "$bin/"
fi

"$bin/trivy" image \
  --cache-dir="$root/.cache/trivy" \
  --scanners=vuln \
  --severity=HIGH,CRITICAL \
  --ignore-unfixed \
  --exit-code=1 \
  --disable-telemetry \
  --skip-version-check \
  "$1"
