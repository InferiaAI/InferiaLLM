#!/usr/bin/env bash
# Both candidates have passed scanning. Publish each worker before its console.
set -euo pipefail
: "${REGISTRY_IMAGE:?}" "${TAGS:?}" "${GITHUB_STEP_SUMMARY:?}"
tags=()
while IFS= read -r tag; do tags+=("$tag"); done <<< "$TAGS"
for tag in "${tags[@]}"; do
  if [[ "$tag" != "$REGISTRY_IMAGE:${tag##*:}" || ! "${tag##*:}" =~ ^[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}$ ]]; then
    echo "Unexpected publication target" >&2
    exit 1
  fi
done
for tag in "${tags[@]}"; do
  for source in inferia-worker:checked inferia-local:checked; do
    target="$tag"
    if [[ "$source" == inferia-worker:checked ]]; then
      target="$REGISTRY_IMAGE-worker:${tag##*:}"
    fi
    docker tag "$source" "$target"
    receipt=$(docker push --quiet "$target")
    echo "$receipt"
    digest=$(docker buildx imagetools inspect "$target" --format '{{json .Manifest}}' | jq -er .digest)
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 1
    printf -- '- `%s@%s`\n' "$target" "$digest" >> "$GITHUB_STEP_SUMMARY"
  done
done
