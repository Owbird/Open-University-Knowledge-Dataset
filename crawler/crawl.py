"""Crawl every URL in full_urls.json with Lightpanda and a Chromium fallback.

For each seed URL the crawl is confined to that exact hostname and its HTML is
written to ``<output>/<hostname>/<page>.html``. Links that point anywhere else
are ignored, so one seed can never wander onto another host.

The crawl is resumable. Each hostname keeps a small ``.crawl_state.json``
beside its pages holding the pending queue, the URLs already handled and the
filename assignments. An interrupted run picks up where it stopped, a host that
finished is skipped on the next run, and a page already on disk is re-parsed
instead of re-fetched. A host whose folder already holds pages but has no state
file rebuilds progress from its seed, reusing saved HTML to rediscover links. Only ``--restart`` ignores all of this and fetches fresh copies of
every page.

Run it from anywhere:

    venv/bin/python crawl.py                  # crawl every seed
    venv/bin/python crawl.py --sites 5        # only the first 5 seeds (quick test)
    venv/bin/python crawl.py --restart        # ignore state and pages, crawl afresh
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

import lxml.html
from scrapling.fetchers import AsyncStealthySession

from browser_backends import FetchedPage, LightpandaSession

HERE = Path(__file__).resolve().parent

HOST_PAGE_CEILING = 4_000
HOST_WORKERS = 10
QUERY_VARIANTS_PER_PATH = 20
STATE_SAVE_INTERVAL = 25
REQUEST_DELAY = 1.0
FETCH_ATTEMPTS = 3
FETCH_DEADLINE = 90
MIN_HTML_WORDS = 40
FETCH_TIMEOUT = 30_000     # per-page timeout in milliseconds
SKIP_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".bmp",
    ".css", ".js", ".mjs", ".json", ".xml", ".rss", ".atom",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".zip", ".rar", ".7z", ".gz", ".tar", ".tgz", ".bz2",
    ".mp3", ".mp4", ".avi", ".mov", ".mkv", ".webm", ".wav",
    ".woff", ".woff2", ".ttf", ".eot", ".otf",
)

SKIP_PATTERNS = re.compile(
    r"([?&](replytocom|share|print|calendar|date|month|year)=|/citationstylelanguage/|/wp-json/|/feed/?$)",
    re.I,
)

STATE_NAME = ".crawl_state.json"


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


def normalize(url: str) -> str:
    """Make a URL canonical: add a root path and drop the fragment.

    Keeps ``https://host`` and ``https://host/`` (and ``/a#x`` vs ``/a#y``)
    from being crawled as if they were different pages.
    """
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
    if (parts.hostname or "").lower() != host:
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

    # Query strings get a short hash so ?page=2 doesn't overwrite ?page=1.
    if parts.query:
        digest = hashlib.sha1(parts.query.encode()).hexdigest()[:8]
        stem, dot, ext = name.rpartition(".")
        name = f"{stem}_{digest}{dot}{ext}"

    if len(name) > 180:
        digest = hashlib.sha1(url.encode()).hexdigest()[:8]
        name = f"{name[:150]}_{digest}.html"
    return name


def page_file(url: str, out_dir: Path, used_names: dict[str, str]) -> Path:
    """Destination path for a URL, recording the name so it stays stable.

    Collisions and very long names get a hash, exactly as before; keeping the
    mapping in the saved state is what lets a resumed run write to the same
    filenames.
    """
    name = filename_for(url)
    if name in used_names and used_names[name] != url:
        name = f"{name[:-5]}_{hashlib.sha1(url.encode()).hexdigest()[:8]}.html"
    used_names[name] = url
    return out_dir / name


def extract_links(body: bytes, url: str) -> list[str]:
    """In-scope links in an HTML document, parsed locally (no network).

    Used for both freshly fetched pages and pages re-read from disk, so a
    resumed run routes the crawl the same way a fresh one would.
    """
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


def html_word_count(page: FetchedPage) -> int:
    if "html" not in page.headers.get("content-type", "").lower():
        return 0
    try:
        tree = lxml.html.fromstring(page.body)
        for node in tree.xpath('//head|//script|//style|//noscript|//template|//svg'):
            node.drop_tree()
        return len(tree.text_content().split())
    except (ValueError, lxml.etree.ParserError):
        return 0


def sparse_html(page: FetchedPage) -> bool:
    return (200 <= page.status < 400
            and "html" in page.headers.get("content-type", "").lower()
            and html_word_count(page) < MIN_HTML_WORDS)


class RecoveringSession:
    def __init__(self):
        self.session = None

    async def close(self):
        session, self.session = self.session, None
        if session is not None:
            try:
                await asyncio.wait_for(session.close(), timeout=15)
            except Exception as exc:
                print(f"    browser cleanup failed: {exc}")

    async def chromium_fetch(self, url: str) -> FetchedPage:
        session = AsyncStealthySession(
            headless=True, timeout=FETCH_TIMEOUT, network_idle=False,
            disable_resources=True, solve_cloudflare=False, retries=1,
        )
        try:
            await asyncio.wait_for(session.__aenter__(), FETCH_DEADLINE)
            page = await asyncio.wait_for(session.fetch(url), FETCH_DEADLINE)
            if page.status in (403, 408, 425, 429) or page.status >= 500:
                raise FetchFailed(f"Chromium HTTP {page.status}")
            result = FetchedPage(page.status, dict(page.headers), page.body, page.url, 'chromium')
            if sparse_html(result) and html_word_count(result) == 0:
                raise FetchFailed("Chromium returned empty HTML")
            return result
        finally:
            try:
                await asyncio.wait_for(session.close(), timeout=15)
            except Exception as exc:
                print(f"    Chromium cleanup failed: {exc}")

    async def fetch(self, url: str) -> FetchedPage:
        for attempt in range(1, FETCH_ATTEMPTS + 1):
            primary = None
            try:
                if self.session is None:
                    self.session = LightpandaSession(FETCH_TIMEOUT)
                primary = await asyncio.wait_for(self.session.fetch(url), FETCH_DEADLINE)
                if primary.status >= 400:
                    raise FetchFailed(f"Lightpanda HTTP {primary.status}")
                if not sparse_html(primary):
                    return primary
                print(f"    Chromium fallback: {url} (Lightpanda returned {html_word_count(primary)} words)")
            except Exception as exc:
                primary = None
                print(f"    Chromium fallback: {url} ({type(exc).__name__}: {exc})")
                await self.close()
            try:
                fallback = await self.chromium_fetch(url)
                if primary is not None and (
                    fallback.status >= 400 or html_word_count(fallback) < html_word_count(primary)
                ):
                    if html_word_count(primary) > 0:
                        return primary
                return fallback
            except Exception as exc:
                if primary is not None and html_word_count(primary) > 0:
                    print(f"    keeping nonempty Lightpanda response; Chromium failed: {exc}")
                    return primary
                await self.close()
                print(f"    retry {attempt}/{FETCH_ATTEMPTS}: {url} ({type(exc).__name__}: {exc})")
                if attempt == FETCH_ATTEMPTS:
                    raise FetchFailed(f"Both browsers failed after {attempt} attempts: {url}") from exc
                await asyncio.sleep(2 ** attempt)


async def save_page(session: RecoveringSession, url: str, out_dir: Path,
                    used_names: dict[str, str],
                    restart: bool = False) -> tuple[list[str] | None, bool]:
    """Fetch one URL and save its HTML.

    Returns ``(links or None, reused)``. Failed and HTTP error responses are
    not saved. A page
    already on disk is re-read instead of re-fetched, unless ``restart`` forces
    a fresh copy.
    """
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
        print(f"    skip {url} ({page.status})")
        if used_names.get(path.name) == url:
            used_names.pop(path.name)
        return None, False

    path.write_bytes(page.body)
    links = extract_links(page.body, url)
    print(f"    saved {path.name} ({page.status}, {page.backend}) -> {len(links)} links")
    return links, False


async def crawl_host(session: RecoveringSession, seed: str, root: Path,
                     restart: bool = False, recover_failed: bool = False) -> tuple[int, bool]:
    """Breadth-first crawl of one hostname.

    Returns ``(pages accounted for, was skipped)``. Progress is written every
    25 processed URLs and on exit, including interruption. Existing
    pages without a state file are reused while rebuilding progress from the
    seed.
    """
    host = host_of(seed)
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
        seen = {u for u in state.get("seen", []) if isinstance(u, str)}
        used_names = {k: v for k, v in state.get("used_names", {}).items()}
        saved = int(state.get("saved", 0))
        print(f"  {host}: resuming ({len(queue)} queued, {saved} saved)")

    variants = Counter(urlsplit(url).path for url in seen | set(failed) if urlsplit(url).query)
    pending = queue
    queue = deque()
    queued: set[str] = set()

    def enqueue(url: str) -> None:
        if url in seen or url in queued or url in failed:
            return
        parts = urlsplit(url)
        if parts.query:
            if variants[parts.path] >= QUERY_VARIANTS_PER_PATH:
                return
            variants[parts.path] += 1
        queue.append(url)
        queued.add(url)

    for url in pending:
        if url not in seen and url not in queued and url not in failed:
            queue.append(url)
            queued.add(url)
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
        })

    checkpoint()
    pages_since_save = 0
    finished = False
    try:
        while queue and saved < HOST_PAGE_CEILING:
            url = queue.popleft()
            queued.remove(url)
            try:
                links, reused = await save_page(session, url, out_dir, used_names,
                                        restart=restart)
            except FetchFailed as exc:
                failed[url] = {
                    "error": str(exc),
                    "cause": str(exc.__cause__) if exc.__cause__ else str(exc),
                    "attempts": FETCH_ATTEMPTS,
                    "failed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                }
                links, reused = None, False
                print(f"  {host}: failed; URL excluded from future resumes ({exc})")
            except BaseException:
                queue.appendleft(url)
                queued.add(url)
                raise
            if url not in failed:
                seen.add(url)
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

    tag = "complete" if finished else f"safety ceiling reached ({HOST_PAGE_CEILING:,} pages)"
    print(f"  {host}: {saved} page(s), {len(failed)} failed, {tag} -> {out_dir}")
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

    mode = "restart" if args.restart else "resume"
    print(f"crawling {len(seeds)} seed(s) into {root} "
          f"({mode} mode; {HOST_WORKERS} workers; Lightpanda with Chromium fallback)")

    pending = asyncio.Queue()
    scheduled_hosts = set()
    for index, seed in enumerate(seeds, start=1):
        host = host_of(seed)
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
    try:
        results = await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    total = sum(count for count, _ in results)
    skipped = sum(count for _, count in results)

    print(f"done: {total} page(s) accounted for under {root}; "
          f"{skipped} host(s) skipped as already complete")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\ninterrupted - progress saved; re-run to resume")
