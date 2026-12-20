#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
publish=false
if [[ "${1:-}" == "--push" ]]; then
  publish=true
  shift
fi
image="${1:-oukd-crawler:latest}"
archive="${2:-dist/oukd-crawler.tar.zst}"

command -v docker >/dev/null
command -v zstd >/dev/null
mkdir -p -- "$(dirname -- "$archive")"
tmp="$(mktemp -- "${archive}.XXXXXX")"
trap 'rm -f -- "$tmp"' EXIT

docker build -t "$image" .
docker image save "$image" | zstd -T2 -3 -o "$tmp" -f
zstd -t "$tmp"
mv -f -- "$tmp" "$archive"
printf 'Exported %s to %s\n' "$image" "$archive"

if [[ "$publish" == true ]]; then
  registry_image="ghcr.io/owbird/oukd-crawler:latest"
  docker image tag "$image" "$registry_image"
  docker image push "$registry_image"
fi
