"""Write periodic crawler progress reports from checkpoints."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import shutil
import subprocess
import time
from urllib.parse import unquote, urlsplit

from url_identity import crawl_trap_reason

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / 'data' / '.monitor'


def check():
    now = datetime.now(timezone.utc)
    totals = Counter()
    hosts = {}
    reviews = []
    for path in sorted((ROOT / 'data').glob('*/.crawl_state.json')):
        try:
            state = json.loads(path.read_text())
        except (OSError, ValueError):
            totals['unreadable_checkpoints'] += 1
            continue
        queue = state.get('queue', [])
        row = dict(saved=state.get('saved', 0), queued=len(queue),
                   processed=len(state.get('seen', [])) + len(state.get('failed', {})),
                   failed=len(state.get('failed', {})), done=bool(state.get('done')),
                   updated_at=state.get('updated_at'))
        hosts[path.parent.name] = row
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
            reviews.append(dict(host=path.parent.name, examples=examples,
                                most_common_paths=paths.most_common(3)))
    with (ROOT / 'data/.crawl.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            running = False
        except BlockingIOError:
            running = True
    disk = shutil.disk_usage(ROOT)
    report = dict(timestamp=now.isoformat(), running=running,
                  totals=dict(totals), hosts=hosts, review_candidates=reviews,
                  disk_free_bytes=disk.free)
    previous = OUTPUT / 'latest.json'
    if previous.exists():
        old = json.loads(previous.read_text())
        minutes = (now - datetime.fromisoformat(old['timestamp'])).total_seconds() / 60
        report['interval_minutes'] = minutes
        report['rates_per_minute'] = {
            key: (totals[key] - old['totals'].get(key, 0)) / minutes
            for key in ('saved', 'processed', 'failed')}
        report['rates_per_minute']['net_queue_reduction'] = (
            old['totals']['queued'] - totals['queued']) / minutes
        report['counter_reset_or_purge'] = any(
            row['saved'] < old['hosts'].get(host, {}).get('saved', 0)
            or row['processed'] < old['hosts'].get(host, {}).get('processed', 0)
            for host, row in hosts.items())
    OUTPUT.mkdir(exist_ok=True)
    stamp = now.strftime('%Y%m%dT%H%M%SZ')
    text = json.dumps(report, indent=2)
    (OUTPUT / (stamp + '.json')).write_text(text)
    tmp = previous.with_suffix('.tmp')
    tmp.write_text(text)
    tmp.replace(previous)
    lines = [f'# Crawler check: {now:%Y-%m-%d %H:%M UTC}', '',
             f'Running: {running}; queue: {totals["queued"]:,}; saved: {totals["saved"]:,}.',
             f'Unfinished hosts: {totals["unfinished_hosts"]}.',
             f'Blocked URLs in queues: {totals["blocked_urls_in_queue"]}; free disk: {disk.free / 2**30:.1f} GiB.']
    if 'rates_per_minute' in report:
        lines.extend(['', f'Rates over {minutes:.1f} minutes:'])
        lines.extend(f'- {key}: {value:.1f}/minute' for key, value in report['rates_per_minute'].items())
        if report['counter_reset_or_purge']:
            lines.append('Counters decreased: a purge/reset affects these rates.')
    lines.extend(['', 'Largest unfinished queues:'])
    for host, row in sorted(hosts.items(), key=lambda item: item[1]['queued'], reverse=True)[:10]:
        if row['queued']:
            lines.append(f'- {host}: {row["queued"]:,} queued, {row["saved"]:,} saved')
    lines.extend(['', 'URL patterns to review (heuristics, not confirmed traps):'])
    for review in reviews:
        lines.append(f'- {review["host"]}: {review["examples"] or review["most_common_paths"]}')
    (OUTPUT / 'latest.md').write_text('\n'.join(lines) + '\n')
    capture = subprocess.run(['tmux', 'capture-pane', '-pt', 'OUKD-0:0.0', '-S', '-200'],
                             capture_output=True, text=True)
    (OUTPUT / (stamp + '.pane.log')).write_text(capture.stdout or capture.stderr)
    print('\n'.join(lines[:5]), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true')
    args = parser.parse_args()
    OUTPUT.mkdir(exist_ok=True)
    with (OUTPUT / 'monitor.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        while True:
            try:
                check()
            except Exception as error:
                print(f'{datetime.now(timezone.utc).isoformat()}: {error}', flush=True)
                if args.once:
                    raise
            if args.once:
                break
            time.sleep(15)
