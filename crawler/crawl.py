"""Crawl saved seed URLs with Lightpanda."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import fcntl
import json
import re
import signal
import time
from collections import Counter, deque
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

import lxml.html

from browser_backends import FetchedPage, LightpandaSession
from url_identity import canonical_host, crawl_trap_reason, url_key

HERE = Path(__file__).resolve().parent

HOST_WORKERS = 100
HOST_FAILURE_LIMIT = 3
HOST_COOLDOWN_SECONDS = 30 * 60
QUERY_VARIANTS_PER_PATH = 20
STATE_SAVE_INTERVAL = 25
REQUEST_DELAY = 1.0
FETCH_ATTEMPTS = 3
FETCH_DEADLINE = 90
FETCH_TIMEOUT = 30_000
SKIP_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".bmp",
    ".css", ".js", ".mjs", ".json", ".xml", ".rss", ".atom",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".zip", ".rar", ".7z", ".gz", ".tar", ".tgz", ".bz2",
    ".mp3", ".mp4", ".avi", ".mov", ".mkv", ".webm", ".wav",
    ".woff", ".woff2", ".ttf", ".eot", ".otf",
)

SKIP_PATTERNS = re.compile(
    r"([?&](replytocom|share|print|calendar|date|month|year)=|/citationstylelanguage/|/wp-json/|/feed(?:/|$))",
    re.I,
)

STATE_NAME = ".crawl_state.json"


@contextmanager
def crawl_lock(root):
    with (root / '.crawl.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Another crawler holds the data lock.')
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def normalize(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path or "/"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def should_follow(url: str, host: str, base: str) -> bool:
    href = url.strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return False
    absolute = urljoin(base, href)
    parts = urlsplit(absolute)
    if parts.scheme not in ("http", "https"):
        return False
    if canonical_host(parts.hostname or "") != canonical_host(host):
        return False
    if crawl_trap_reason(absolute):
        return False
    if SKIP_PATTERNS.search(parts.path + ("?" + parts.query if parts.query else "")):
        return False
    if parts.path.lower().endswith(SKIP_EXTENSIONS):
        return False
    return True


def filename_for(url: str) -> str:
    parts = urlsplit(url)
    path = parts.path
    if not path or path.endswith("/"):
        path += "index.html"

    name = path.strip("/").replace("/", "_")
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name) or "index.html"
    if not name.endswith(".html"):
        name += ".html"


    if parts.query:
        digest = hashlib.sha1(parts.query.encode()).hexdigest()[:8]
        stem, dot, ext = name.rpartition(".")
        name = f"{stem}_{digest}{dot}{ext}"

    if len(name) > 180:
        digest = hashlib.sha1(url.encode()).hexdigest()[:8]
        name = f"{name[:150]}_{digest}.html"
    return name


def page_file(url: str, out_dir: Path, used_names: dict[str, str]) -> Path:
    name = filename_for(url)
    if name in used_names and url_key(used_names[name]) != url_key(url):
        for existing_name, existing_url in used_names.items():
            if url_key(existing_url) == url_key(url):
                return out_dir / existing_name
        name = f"{name[:-5]}_{hashlib.sha1(url_key(url).encode()).hexdigest()[:8]}.html"
    used_names.setdefault(name, url)
    return out_dir / name


def extract_links(body: bytes, url: str) -> list[str]:
    host = host_of(url)
    try:
        tree = lxml.html.fromstring(body)
    except Exception:
        return []
    links = []
    for href in tree.xpath("//a/@href"):
        if should_follow(href, host, url):
            links.append(normalize(urljoin(url, href)))
    return links


def state_path(out_dir: Path) -> Path:
    return out_dir / STATE_NAME


def load_state(out_dir: Path) -> dict | None:
    path = state_path(out_dir)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return state if isinstance(state, dict) else None


def save_state(out_dir: Path, state: dict) -> None:
    state["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path = state_path(out_dir)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def has_pages(out_dir: Path) -> bool:
    return any(out_dir.glob("*.html"))


class FetchFailed(RuntimeError):
    pass


class RecoveringSession:
    def __init__(self):
        self.session = None

    async def close(self):
        session, self.session = self.session, None
        if session is not None:
            try:
                await session.close()
            except Exception as exc:
                print(f"    browser cleanup failed: {exc}")

    async def fetch(self, url: str) -> FetchedPage:
        for attempt in range(1, FETCH_ATTEMPTS + 1):
            try:
                if self.session is None:
                    self.session = LightpandaSession(FETCH_TIMEOUT)
                page = await asyncio.wait_for(self.session.fetch(url), FETCH_DEADLINE)
                if page.status in (403, 408, 425, 429) or page.status >= 500:
                    raise FetchFailed(f"Lightpanda HTTP {page.status}")
                if (200 <= page.status < 400
                        and "html" in page.headers.get("content-type", "").lower()
                        and not page.body.strip()):
                    raise FetchFailed("Lightpanda returned empty HTML")
                return page
            except Exception as exc:
                await self.close()
                print(f"    Lightpanda attempt {attempt}/{FETCH_ATTEMPTS} failed: "
                      f"{url} ({type(exc).__name__}: {exc})")
                if attempt == FETCH_ATTEMPTS:
                    raise FetchFailed(f"Lightpanda failed after {attempt} attempts: {url}") from exc
                await asyncio.sleep(2 ** attempt)


async def save_page(session: RecoveringSession, url: str, out_dir: Path,
                    used_names: dict[str, str],
                    restart: bool = False) -> tuple[list[str] | None, bool]:
    path = page_file(url, out_dir, used_names)

    if not restart and path.exists():
        links = extract_links(path.read_bytes(), url)
        print(f"    reuse {path.name} -> {len(links)} links")
        return links, True

    try:
        page = await session.fetch(url)
    except Exception:
        if used_names.get(path.name) == url:
            used_names.pop(path.name)
        raise

    content_type = str(page.headers.get("content-type", "")).lower()
    if "html" not in content_type or page.status >= 400:
        print(f"    skip {url} ({page.status}, {content_type or 'unknown content type'})")
        if used_names.get(path.name) == url:
            used_names.pop(path.name)
        return None, False

    temporary = path.with_name(path.name + ".download.tmp")
    temporary.write_bytes(page.body)
    temporary.replace(path)
    links = extract_links(page.body, url)
    print(f"    saved {path.name} ({page.status}, {page.backend}) -> {len(links)} links")
    return links, False


async def crawl_host(session: RecoveringSession, seed: str, root: Path,
                     restart: bool = False, recover_failed: bool = False) -> tuple[int, bool]:
    host = canonical_host(host_of(seed))
    if not host:
        print(f"  skip (no hostname): {seed}")
        return 0, False

    out_dir = root / host
    out_dir.mkdir(parents=True, exist_ok=True)

    state = None if restart else load_state(out_dir)
    if state is not None and recover_failed:
        names = dict(state.get("used_names", {}))
        missing = [
            url for url in state.get("seen", [])
            if url not in state.get("failed", {})
            and should_follow(url, host, seed)
            and not page_file(url, out_dir, names).is_file()
        ]
        if missing:
            missing_set = set(missing)
            state["seen"] = [url for url in state.get("seen", []) if url not in missing_set]
            state["queue"] = list(dict.fromkeys(missing + state.get("queue", [])))
            state["done"] = False
            print(f"  {host}: recovered {len(missing)} unsaved URLs for retry")
    if state is not None and state.get("done"):
        print(f"  {host}: already done, skipping")
        return int(state.get("saved", 0)), True
    if not restart and state is None and has_pages(out_dir):
        print(f"  {host}: pages present but no state, rebuilding progress "
              f"from saved HTML")

    failed = dict(state.get("failed", {})) if state is not None else {}
    consecutive_failures = int((state or {}).get("consecutive_failures", 0))
    cooldown_until = (state or {}).get("cooldown_until")
    last_host_error = (state or {}).get("last_host_error")

    if state is None:
        queue = deque([normalize(seed)])
        seen: set[str] = set()
        used_names: dict[str, str] = {}
        saved = 0
    else:
        queue = deque(dict.fromkeys(
            u for u in state.get("queue", [])
            if isinstance(u, str) and should_follow(u, host, seed)
        ))
        seen = set({url_key(u): u for u in state.get("seen", []) if isinstance(u, str)}.values())
        used_names = {k: v for k, v in state.get("used_names", {}).items()}
        saved = int(state.get("saved", 0))
        print(f"  {host}: resuming ({len(queue)} queued, {saved} saved)")

    seen_keys = {url_key(url) for url in seen}
    failed_keys = {url_key(url) for url in failed}
    variants = Counter(urlsplit(url).path for url in seen | set(failed) if urlsplit(url).query)
    pending = queue
    queue = deque()
    queued: set[str] = set()

    def enqueue(url: str) -> None:
        key = url_key(url)
        if key in seen_keys or key in queued or key in failed_keys:
            return
        parts = urlsplit(url)
        if parts.query:
            if variants[parts.path] >= QUERY_VARIANTS_PER_PATH:
                return
            variants[parts.path] += 1
        queue.append(url)
        queued.add(key)

    for url in pending:
        key = url_key(url)
        if key not in seen_keys and key not in queued and key not in failed_keys:
            queue.append(url)
            queued.add(key)
            parts = urlsplit(url)
            if parts.query:
                variants[parts.path] += 1

    def checkpoint(done: bool = False) -> None:
        save_state(out_dir, {
            "host": host,
            "seed": seed,
            "done": done,
            "queue": list(queue),
            "seen": list(seen),
            "failed": failed,
            "used_names": used_names,
            "saved": saved,
            "aliases": (state or {}).get("aliases", [host]),
            "identity_version": 1,
            "consecutive_failures": consecutive_failures,
            "cooldown_until": cooldown_until,
            "last_host_error": last_host_error,
        })

    checkpoint()
    pages_since_save = 0
    finished = False
    try:
        while queue:
            if cooldown_until:
                delay = (datetime.fromisoformat(cooldown_until)
                         - datetime.now(timezone.utc)).total_seconds()
                if delay > 0:
                    print(f"  {host}: cooling down until {cooldown_until}; "
                          f"{len(queue)} URLs preserved", flush=True)
                    await session.close()
                    await asyncio.sleep(delay)
                cooldown_until = None
                consecutive_failures = 0
                checkpoint()
            url = queue.popleft()
            key = url_key(url)
            queued.remove(key)
            try:
                links, reused = await save_page(session, url, out_dir, used_names,
                                        restart=restart)
            except FetchFailed as exc:
                # Keep URLs pending during host outages.
                queue.append(url)
                queued.add(key)
                consecutive_failures += 1
                last_host_error = {
                    "url": url,
                    "error": str(exc),
                    "cause": str(exc.__cause__) if exc.__cause__ else str(exc),
                    "attempts": FETCH_ATTEMPTS,
                    "failed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
                if consecutive_failures >= HOST_FAILURE_LIMIT:
                    cooldown_until = datetime.fromtimestamp(
                        time.time() + HOST_COOLDOWN_SECONDS, timezone.utc).isoformat(timespec='seconds')
                checkpoint()
                print(f"  {host}: URL kept queued after exhausted retries "
                      f"({consecutive_failures}/{HOST_FAILURE_LIMIT} consecutive failures): {url}")
                if not cooldown_until:
                    await asyncio.sleep(REQUEST_DELAY)
                continue
            except BaseException:
                queue.appendleft(url)
                queued.add(key)
                raise
            consecutive_failures = 0
            last_host_error = None
            if key not in failed_keys:
                seen.add(url)
                seen_keys.add(key)
            if links is not None:
                saved += 1
                for link in links:
                    enqueue(link)

            pages_since_save += 1
            if pages_since_save >= STATE_SAVE_INTERVAL:
                checkpoint()
                pages_since_save = 0
            if not reused:
                await asyncio.sleep(REQUEST_DELAY)
        finished = not queue
    finally:
        checkpoint(done=finished)

    print(f"  {host}: {saved} page(s), {len(failed)} failed, complete -> {out_dir}")
    return saved, False


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--urls", default=str(HERE / "full_urls.json"),
                        help="JSON file with the seed URLs")
    parser.add_argument("--output", default=str(HERE.parent / "data"),
                        help="root output folder (default: <repo>/data)")
    parser.add_argument("--sites", type=int, default=0,
                        help="only crawl the first N seeds (0 = all)")
    parser.add_argument("--restart", action="store_true",
                        help="ignore saved state and existing pages, re-crawling "
                             "every host from its seed and fetching fresh copies")
    parser.add_argument("--recover-failed", action="store_true",
                        help="retry previously seen URLs without a saved file; legacy "
                             "state cannot distinguish timeouts from intentional skips")
    args = parser.parse_args()

    seeds = json.loads(Path(args.urls).read_text())
    if args.sites:
        seeds = seeds[: args.sites]
    root = Path(args.output).resolve()
    root.mkdir(parents=True, exist_ok=True)

    with crawl_lock(root):
        await run_crawl(seeds, root, args)


async def run_crawl(seeds, root, args):
    mode = "restart" if args.restart else "resume"
    print(f"crawling {len(seeds)} seed(s) into {root} "
          f"({mode} mode; {HOST_WORKERS} workers; "
          f"Lightpanda only)")

    pending = asyncio.Queue()
    scheduled_hosts = set()
    for index, seed in enumerate(seeds, start=1):
        host = canonical_host(host_of(seed))
        if host not in scheduled_hosts:
            scheduled_hosts.add(host)
            pending.put_nowait((index, seed))

    async def worker() -> tuple[int, int]:
        total = skipped = 0
        while not pending.empty():
            index, seed = pending.get_nowait()
            print(f"[{index}/{len(seeds)}] {seed}")
            session = RecoveringSession()
            try:
                count, was_skipped = await crawl_host(
                    session, seed, root, restart=args.restart,
                    recover_failed=args.recover_failed,
                )
            except Exception as exc:
                print(f"  failed ({type(exc).__name__}: {exc})")
                continue
            finally:
                await session.close()
            total += count
            skipped += was_skipped
        return total, skipped

    tasks = [asyncio.create_task(worker()) for _ in range(min(HOST_WORKERS, pending.qsize()))]
    stopping_at = None

    def request_stop(signum, frame):
        nonlocal stopping_at
        if stopping_at is not None:
            if time.monotonic() - stopping_at >= 30:
                signal.default_int_handler(signum, frame)
            return
        stopping_at = time.monotonic()
        print("\nStopping: saving progress and closing browsers. Please wait. "
              "Ctrl+C after 30 seconds forces exit.", flush=True)
        for task in tasks:
            if not task.done() and not task.cancelling():
                task.cancel()

    previous_handler = signal.signal(signal.SIGINT, request_stop)
    try:
        try:
            results = await asyncio.gather(*tasks)
        except asyncio.CancelledError:
            if stopping_at is None:
                raise
            results = []
    finally:
        try:
            for task in tasks:
                if not task.done() and not task.cancelling():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            signal.signal(signal.SIGINT, previous_handler)
    if stopping_at is not None:
        print("Stopped. Progress saved and browser cleanup finished.")
        return
    total = sum(count for count, _ in results)
    skipped = sum(count for _, count in results)

    print(f"done: {total} page(s) accounted for under {root}; "
          f"{skipped} host(s) skipped as already complete")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\ninterrupted - progress saved; re-run to resume")
