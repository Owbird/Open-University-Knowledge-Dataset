#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
snapshot=${1:?Usage: run_pipeline.sh SNAPSHOT [crawler options...]}
shift
[[ $snapshot =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]*$ ]] || { echo 'Invalid snapshot name' >&2; exit 2; }
python=${PYTHON:-python3}
work="release/$snapshot-work"
"$python" -u crawler/crawl.py --snapshot "$snapshot" "$@"
"$python" -u indexer/build_catalogue.py --snapshot "$snapshot" -o "$work/inventory.csv"
"$python" -u indexer/build_corpus.py --snapshot "$snapshot" -o "$work/corpus.jsonl"
"$python" -u build_release.py --snapshot "$snapshot" --output-dir "release/$snapshot"
