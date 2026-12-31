#!/bin/sh
# Stage the same three files for a Linux worker image or release archive.
set -eu
if [ "$#" -ne 2 ]; then
    echo "Usage: sh package.sh <goarch> <output directory>" >&2
    exit 2
fi
mkdir -p "$2"
out=$(cd "$2" && pwd)
cd "$(dirname "$0")"
export CGO_ENABLED=0 GOOS=linux GOARCH="$1" LC_ALL=C
go build -mod=readonly -buildvcs=false -trimpath -ldflags="-s -w" -o "$out/worker" ./cmd/worker
cp LICENSE "$out/"

# Collect the licenses that apply to the selected packages, including nested
# licenses for vendored code and the Go standard library. Exclude test modules.
packages=$(go list -mod=readonly -deps -f \
    '{{if .Standard}}Go|{{.Root}}|{{.Dir}}{{else if not .Module.Main}}{{.Module.Path}} {{.Module.Version}}|{{.Module.Dir}}|{{.Dir}}{{end}}' ./cmd/worker)
directories=$(printf '%s\n' "$packages" | while IFS='|' read -r name root dir; do
    [ -n "$name" ] || continue
    while [ -n "$dir" ]; do
        printf '%s|%s|%s\n' "$name" "$root" "$dir"
        [ "$dir" = "$root" ] && break
        dir=${dir%/*}
    done
done | sort -u)

toolchain=$(go env GOVERSION)
while IFS='|' read -r name root dir; do
    if [ "$dir" = "$root" ] && [ ! -f "$dir/LICENSE" ] && [ ! -f "$dir/LICENSE.txt" ]; then
        echo "Missing license for $name" >&2
        exit 1
    fi
    if [ "$name" = Go ]; then name="Go $toolchain"; fi
    for file in "$dir"/LICENSE* "$dir"/NOTICE* "$dir"/COPYING* "$dir"/PATENTS; do
        [ -f "$file" ] || continue
        printf '\n--- %s / %s ---\n\n' "$name" "${file#"$root"/}"
        cat "$file"
    done
done > "$out/THIRD_PARTY_NOTICES" <<EOF
$directories
EOF
