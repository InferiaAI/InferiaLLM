#!/usr/bin/env bash
# Run from a checkout matching the downloaded release. Never use its editable packages.
set -euo pipefail
umask 077
assets=$(cd "${1:?Usage: scripts/smoke/release.sh DOWNLOAD_DIRECTORY [--preview]}" && pwd)
cd "$(dirname "$0")/../.."
mode=${2:---check-preview}
case "$mode" in
  --preview|--check-preview) ;;
  *) echo "Expected --preview or --check-preview" >&2; exit 2 ;;
esac
(( EUID != 0 )) || { echo "PostgreSQL needs an unprivileged user" >&2; exit 1; }

lab=$(mktemp -d)
trap 'rm -rf -- "$lab"' EXIT
unset VIRTUAL_ENV PYTHONPATH
export UV_PROJECT_ENVIRONMENT="$lab/venv"
uv sync --locked --python 3.12 --no-default-groups --no-install-workspace \
  --package inferiallm --package inferia-managed-endpoints --package inferia-hosted
python="$lab/venv/bin/python"
version=$("$python" -c 'import tomllib; print(tomllib.load(open("pyproject.toml", "rb"))["project"]["version"])')
wheels=("$assets"/{inferiallm,inferia_managed_endpoints,inferia_hosted}-"$version"-py3-none-any.whl)
uv pip install --python "$python" --no-deps --no-index "${wheels[@]}"
uv pip check --python "$python"
"$python" - <<'PY'
from pathlib import Path
import sysconfig

index = Path(sysconfig.get_path("purelib")) / "dashboard/index.html"
if not index.is_file() or not index.stat().st_size:
    raise SystemExit("The installed release is missing its dashboard")
PY
"$lab/venv/bin/inferiallm" --version

if [[ "$mode" == --check-preview ]]; then
  case "$(uname -s)-$(uname -m)" in
    Linux-x86_64) arch=amd64 ;;
    Linux-aarch64) arch=arm64 ;;
    Darwin-*) arch= ;;
    *) echo "Use Linux x86-64 or ARM64 for the worker test" >&2; exit 1 ;;
  esac
  export INFERIA_LAB_WORKER_BINARY="$lab/worker"
  if [[ -n "$arch" ]]; then
    tar -xOzf "$assets/inferia-worker-linux-$arch.tar.gz" worker > "$lab/worker"
    chmod 700 "$lab/worker"
  else
    echo "macOS needs a native worker. Building it from this checkout."
    (cd apps/worker && CGO_ENABLED=0 go build -mod=readonly -trimpath -o "$lab/worker" ./cmd/worker)
  fi
fi
bash scripts/smoke/with-simulator.sh "$python" -u -m scripts.smoke.lab "$mode" \
  --phases 5x5,10x10,5x5 --p99-ms 2000
