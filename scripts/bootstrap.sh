#!/usr/bin/env bash
# Install the pinned development tools into .tools, and nowhere else.
# Every download is checked against a SHA-256 before it is moved into place.
# Usage: bootstrap.sh [lab]. With "lab" it installs only what the lab needs.
set -euo pipefail

UV_VERSION="0.14.0"
UV_URL="https://github.com/astral-sh/uv/releases/download/0.14.0/uv-x86_64-unknown-linux-gnu.tar.gz"
UV_SHA256="5ef099434875a9c9178db4c6d058b829f9b0619aaf9258ee38dec848acc216b9"

GITLEAKS_VERSION="8.30.1"
GITLEAKS_URL="https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_x64.tar.gz"
GITLEAKS_SHA256="551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb"

ACTIONLINT_VERSION="1.7.12"
ACTIONLINT_URL="https://github.com/rhysd/actionlint/releases/download/v1.7.12/actionlint_1.7.12_linux_amd64.tar.gz"
ACTIONLINT_SHA256="8aca8db96f1b94770f1b0d72b6dddcb1ebb8123cb3712530b08cc387b349a3d8"

OSV_SCANNER_VERSION="2.7.1"
OSV_SCANNER_URL="https://github.com/google/osv-scanner/releases/download/v2.7.1/osv-scanner_linux_amd64"
OSV_SCANNER_SHA256="fb7dab19a8bd9bbe5c3189f09d4b7ee1820c9553a23bac202648a56efd2f6ee8"

TOFU_VERSION="1.13.11"
TOFU_URL="https://github.com/opentofu/opentofu/releases/download/v1.13.11/tofu_1.13.11_linux_amd64.tar.gz"
TOFU_SHA256="a1a6709a90d0e83a8ad8108df9a1aeec7e9d33127670e5a4ccbe244125a79e44"

KIND_VERSION="0.33.0"
KIND_URL="https://github.com/kubernetes-sigs/kind/releases/download/v0.33.0/kind-linux-amd64"
KIND_SHA256="aee6151561422756b764a4ae28e7f44cda5af5a9eead3cc9985112b1de8d8e0d"

PYTHON_VERSION="3.15.3"

fail() {
  echo "bootstrap: $*" >&2
  exit 1
}

chosen="${1:-dev}"
[[ "$chosen" =~ ^(dev|lab)$ ]] || fail "usage: bootstrap.sh [lab]"

# wanted <set>: does the chosen set of tools include this one?
wanted() {
  [ "$chosen" = "$1" ]
}

platform="$(uname -s) $(uname -m)"
[ "$platform" = "Linux x86_64" ] || fail "only Linux x86_64 is supported, not $platform"

for command in curl sha256sum tar; do
  command -v "$command" >/dev/null || fail "$command is required but not installed"
done

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
tools="$root/.tools"
bin="$tools/bin"
mkdir -p "$bin"
work="$(mktemp -d "$tools/bootstrap.XXXXXX")"
trap 'rm -rf -- "$work"' EXIT

# has_version <version> <command...>: is this exact version printed by the tool?
has_version() {
  local version="$1" output
  shift
  [ -x "$1" ] || return 1
  output="$("$@" 2>/dev/null)" || return 1
  grep -qE "(^|[^0-9.])${version//./\\.}([^0-9.]|\$)" <<<"$output"
}

# download <url> <sha256> <file>
download() {
  curl --fail --silent --show-error --location \
    --proto '=https' --proto-redir '=https' --tlsv1.2 \
    --retry 3 --output "$3" "$1" || fail "download failed: $1"
  echo "$2  $3" | sha256sum --check --status || fail "SHA-256 mismatch, file not installed: $1"
}

# install_binary <file>: move it into place in one step
install_binary() {
  chmod 755 "$1"
  mv -f -- "$1" "$bin/"
}

if has_version "$UV_VERSION" "$bin/uv" --version; then
  echo "uv $UV_VERSION is already installed"
else
  download "$UV_URL" "$UV_SHA256" "$work/uv.tar.gz"
  tar -xzf "$work/uv.tar.gz" -C "$work" --strip-components=1 --no-same-owner
  install_binary "$work/uv"
  install_binary "$work/uvx"
  echo "installed uv $UV_VERSION"
fi

if ! wanted dev; then
  :
elif has_version "$GITLEAKS_VERSION" "$bin/gitleaks" version; then
  echo "gitleaks $GITLEAKS_VERSION is already installed"
else
  download "$GITLEAKS_URL" "$GITLEAKS_SHA256" "$work/gitleaks.tar.gz"
  tar -xzf "$work/gitleaks.tar.gz" -C "$work" --no-same-owner gitleaks
  install_binary "$work/gitleaks"
  echo "installed gitleaks $GITLEAKS_VERSION"
fi

if ! wanted dev; then
  :
elif has_version "$ACTIONLINT_VERSION" "$bin/actionlint" -version; then
  echo "actionlint $ACTIONLINT_VERSION is already installed"
else
  download "$ACTIONLINT_URL" "$ACTIONLINT_SHA256" "$work/actionlint.tar.gz"
  tar -xzf "$work/actionlint.tar.gz" -C "$work" --no-same-owner actionlint
  install_binary "$work/actionlint"
  echo "installed actionlint $ACTIONLINT_VERSION"
fi

if ! wanted dev; then
  :
elif has_version "$OSV_SCANNER_VERSION" "$bin/osv-scanner" --version; then
  echo "osv-scanner $OSV_SCANNER_VERSION is already installed"
else
  download "$OSV_SCANNER_URL" "$OSV_SCANNER_SHA256" "$work/osv-scanner"
  install_binary "$work/osv-scanner"
  echo "installed osv-scanner $OSV_SCANNER_VERSION"
fi

if ! wanted dev; then
  :
elif has_version "$TOFU_VERSION" "$bin/tofu" version; then
  echo "OpenTofu $TOFU_VERSION is already installed"
else
  download "$TOFU_URL" "$TOFU_SHA256" "$work/tofu.tar.gz"
  tar -xzf "$work/tofu.tar.gz" -C "$work" --no-same-owner tofu
  install_binary "$work/tofu"
  echo "installed OpenTofu $TOFU_VERSION"
fi

if ! wanted lab; then
  :
elif has_version "$KIND_VERSION" "$bin/kind" version; then
  echo "kind $KIND_VERSION is already installed"
else
  download "$KIND_URL" "$KIND_SHA256" "$work/kind"
  install_binary "$work/kind"
  echo "installed kind $KIND_VERSION"
fi

# uv checks Python's SHA-256 itself, against the list built into the pinned uv.
export UV_PYTHON_INSTALL_DIR="$tools/python"
export UV_CACHE_DIR="$root/.cache/uv"
python="$UV_PYTHON_INSTALL_DIR/cpython-$PYTHON_VERSION-linux-x86_64-gnu/bin/python3"
if has_version "$PYTHON_VERSION" "$python" --version; then
  echo "Python $PYTHON_VERSION is already installed"
else
  # The Makefile sets UV_PYTHON_DOWNLOADS=never. "manual" allows only this command.
  # Without --no-bin, uv also writes a link into the home directory.
  UV_PYTHON_DOWNLOADS=manual "$bin/uv" python install --no-bin "$PYTHON_VERSION"
  echo "installed Python $PYTHON_VERSION"
fi
