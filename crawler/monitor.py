"""Report crawler progress from PostgreSQL checkpoints."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import time
from urllib.parse import unquote, urlsplit

from url_identity import crawl_trap_reason

ROOT = Path(__file__).resolve().parent.parent


def check(store, previous=None):
    now = datetime.now(timezone.utc)
    totals = Counter()
    hosts = {}
    reviews = []
    for host, state in store.checkpoints():
        if not host or not isinstance(state, dict):
            totals['unreadable_checkpoints'] += 1
            continue
        queue = state.get('queue', [])
        row = dict(saved=state.get('saved', 0), queued=len(queue),
                   processed=len(state.get('seen', [])) + len(state.get('failed', {})),
                   failed=len(state.get('failed', {})), done=bool(state.get('done')),
                   updated_at=state.get('updated_at'))
        hosts[host] = row
        for key in ('saved', 'queued', 'processed', 'failed'):
            totals[key] += row[key]
        totals['unfinished_hosts'] += not row['done']
        paths = Counter()
        examples = []
        for url in queue:
            reason = crawl_trap_reason(url)
            totals['blocked_urls_in_queue'] += bool(reason)
            parts = urlsplit(url)
            paths[parts.path] += 1
            segments = [s for s in unquote(parts.path).split('/') if s]
            if (reason or len(segments) >= 8 or len(segments) - len(set(segments)) >= 2):
                if len(examples) < 3:
                    examples.append(url)
        if examples or (paths and paths.most_common(1)[0][1] > 50):
            reviews.append(dict(host=host, examples=examples,
                                most_common_paths=paths.most_common(3)))
    report = dict(timestamp=now.isoformat(), snapshot=store.name, active=store.is_active(),
                  totals=dict(totals), hosts=hosts, review_candidates=reviews)
    if previous:
        elapsed = (now - datetime.fromisoformat(previous['timestamp'])).total_seconds() / 60
        if elapsed > 0:
            report['interval_minutes'] = elapsed
            report['rates_per_minute'] = {
                key: (totals[key] - previous['totals'].get(key, 0)) / elapsed
                for key in ('saved', 'processed', 'failed')
            }
            report['rates_per_minute']['net_queue_reduction'] = (
                previous['totals'].get('queued', 0) - totals['queued']) / elapsed
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', help='PostgreSQL snapshot name')
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    from postgres.crawl_store import open_snapshot

    previous = None
    with open_snapshot(args.snapshot, lock=False) as store:
        while True:
            previous = check(store, previous)
            print(json.dumps(previous), flush=True)
            if args.once:
                break
            time.sleep(15)
