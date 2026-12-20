#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
mode="${1:-}"
registry_image="ghcr.io/owbird/oukd-crawler:latest"
if [[ "$mode" == "--push" || "$mode" == "--push-only" ]]; then
  shift
fi
image="${1:-oukd-crawler:latest}"
archive="${2:-dist/oukd-crawler.tar.zst}"

command -v docker >/dev/null
if [[ "$mode" == "--push-only" ]]; then
  exec docker buildx build --output "type=registry,name=$registry_image,store=false" .
fi

command -v zstd >/dev/null
mkdir -p -- "$(dirname -- "$archive")"
tmp="$(mktemp -- "${archive}.XXXXXX")"
trap 'rm -f -- "$tmp"' EXIT

docker build -t "$image" .
docker image save "$image" | zstd -T2 -3 -o "$tmp" -f
zstd -t "$tmp"
mv -f -- "$tmp" "$archive"
printf 'Exported %s to %s\n' "$image" "$archive"

if [[ "$mode" == "--push" ]]; then
  docker image tag "$image" "$registry_image"
  docker image push "$registry_image"
fi
