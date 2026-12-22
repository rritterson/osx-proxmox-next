#!/usr/bin/env bash
# Run the inspected script from a detached checkout of the approved revision.
set -euo pipefail
umask 077
export PATH=/usr/sbin:/usr/bin:/sbin:/bin

die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
usage() { printf '%s\n' 'Usage: bash install.sh --commit FULL_SHA [--dry-run]'; }
sha=''
preview=false
while (( $# )); do
  case "$1" in
    --commit)
      (( $# >= 2 )) || die "Missing commit"
      [[ -z "$sha" ]] || die "Specify --commit once"
      sha=$2; shift 2 ;;
    --dry-run) preview=true; shift ;;
    --help) usage; exit 0 ;;
    *) die "Unknown argument. Run --help." ;;
  esac
done
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || die "Pass the reviewed full Git commit SHA"
for name in OSX_NEXT_REPO_URL OSX_NEXT_REPO_DIR OSX_NEXT_BRANCH OSX_NEXT_VENV_DIR OSX_NEXT_LOG_FILE; do
  [[ ! -v "$name" ]] || die "Legacy environment overrides are disabled"
done

source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
git_source() {
  env -i PATH="$PATH" GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
    git --no-replace-objects -c core.attributesFile=/dev/null -C "$source_dir" "$@"
}
trusted_dir() {
  local mode
  [[ -d "$1" && ! -L "$1" && $(stat -c '%u' -- "$1") == 0 ]] || die "Unsafe directory: $1"
  mode=$(stat -c '%a' -- "$1")
  (( (8#$mode & 022) == 0 )) || die "Writable by another user: $1"
}
if ! "$preview"; then
  [[ "$EUID" == 0 ]] || die "Installation under /opt requires root"
  ancestor=$source_dir
  while :; do
    trusted_dir "$ancestor"
    [[ "$ancestor" != / ]] || break
    ancestor=$(dirname -- "$ancestor")
  done
  trusted_dir "$source_dir/.git"
  # Local attributes can change the contents produced by git archive.
  [[ ! -e "$source_dir/.git/info/attributes" && ! -L "$source_dir/.git/info/attributes" ]] \
    || die "Remove local archive attributes or make a fresh trusted checkout"
  [[ ! -e "$source_dir/.git/objects/info/alternates" ]] \
    || die "Make a fresh checkout with its own Git objects"
  unsafe=$(find "$source_dir/.git" \( -type l -o ! -user root -o -perm /022 \) -print -quit)
  [[ -z "$unsafe" ]] || die "Git metadata must be root-owned and protected from other users"
fi
[[ -d "$source_dir/.git" && ! -L "$source_dir/.git" ]] || die "Run from a regular Git checkout"
[[ $(git_source rev-parse HEAD) == "$sha" ]] || die "Checkout does not match approval"
if git_source symbolic-ref -q HEAD >/dev/null; then
  die "Check out the approved commit with git checkout --detach"
fi
git_source show "$sha:install.sh" | cmp -s -- "$source_dir/install.sh" - \
  || die "Bootstrap differs from the approved commit"
tree=$(git_source rev-parse "$sha^{tree}")

base=/opt/osx-proxmox-next-releases
release=$base/$sha
venv=$release/venv
if "$preview"; then
  printf '%s\n' "Source: $sha" "Create: $release, $release/audit.log, $venv" \
    "Prerequisites (install separately): git python3 python3-venv ca-certificates" \
    "Commands: git archive, tar, python3 -m venv, pip --require-hashes, pip --no-build-isolation --no-deps" \
    "Downloads: PyPI wheels pinned by requirements.lock and requirements-build.lock" \
    "No changes to VM, KVM, APT, network, host symlinks, or existing releases."
  exit 0
fi

[[ "$EUID" == 0 ]] || die "Installation under /opt requires root"
[[ "$(uname -m)" == x86_64 ]] && command -v qm >/dev/null || die "Run on an x86-64 Proxmox VE node"
python3 -I -c 'import sys; sys.exit(sys.version_info < (3, 9))' || die "Python 3.9+ required"
trusted_dir /opt
if [[ ! -e "$base" && ! -L "$base" ]]; then mkdir -- "$base"; fi
trusted_dir "$base"
if [[ -e "$release" || -L "$release" ]]; then
  trusted_dir "$release"
  if [[ -f "$release/.installed" && ! -L "$release/.installed" &&
        $(cat -- "$release/.installed") == "$sha" && -x "$venv/bin/osx-next-cli" ]]; then
    printf 'Already installed: %s\n' "$venv/bin/osx-next-cli"
    exit 0
  fi
  die "Release directory already exists. Inspect and quarantine it before retrying."
fi
mkdir -- "$release"
audit() { printf '%s %s\n' "$(date -u +'%FT%TZ')" "$*" >> "$release/audit.log"; }
finish() {
  local status=$?
  audit "bootstrap_finished status=$status"
  return "$status"
}
trap finish EXIT
audit "source_commit=$sha source_tree=$tree"
mkdir -- "$release/source"
git_source archive "$sha" | tar -x -C "$release/source"
python3 -I -m venv "$venv"
pip_run() {
  local var
  local -a proxy_env=()
  for var in HTTPS_PROXY HTTP_PROXY NO_PROXY https_proxy http_proxy no_proxy REQUESTS_CA_BUNDLE SSL_CERT_FILE; do
    if [[ -v "$var" ]]; then proxy_env+=("$var=${!var}"); fi
  done
  env -i PATH="$PATH" PIP_CONFIG_FILE=/dev/null "${proxy_env[@]}" \
    "$venv/bin/python" -I -m pip --disable-pip-version-check --no-cache-dir "$@"
}
cd -- "$release/source"
audit "dependency_locks $(sha256sum requirements-build.lock requirements.lock | tr '\n' ' ')"
pip_run install --index-url https://pypi.org/simple --only-binary=:all: --require-hashes \
  -r requirements-build.lock -r requirements.lock
pip_run install --no-index --no-build-isolation --no-deps .
pip_run check
"$venv/bin/osx-next-cli" --version
printf '%s\n' "$sha" > "$release/.installed"
printf 'Installed: %s\n' "$venv/bin/osx-next-cli"
