"""Crawl every URL in full_urls.json with Scrapling and save the raw HTML.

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

    venv/bin/python crawl.py                  # crawl every seed (resumes)
    venv/bin/python crawl.py --sites 5        # only the first 5 seeds (quick test)
    venv/bin/python crawl.py --limit 20       # stop after 20 pages per host
    venv/bin/python crawl.py --restart        # ignore state and pages, crawl afresh
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

import lxml.html
from scrapling.fetchers import AsyncStealthySession

HERE = Path(__file__).resolve().parent

MAX_PAGES_PER_HOST = 100
REQUEST_DELAY = 1.0
FETCH_TIMEOUT = 30_000     # per-page timeout in milliseconds
SKIP_EXTENSIONS = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".ico", ".bmp",
    ".css", ".js", ".mjs", ".json", ".xml", ".rss", ".atom",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
    ".zip", ".rar", ".7z", ".gz", ".tar", ".tgz", ".bz2",
    ".mp3", ".mp4", ".avi", ".mov", ".mkv", ".webm", ".wav",
    ".woff", ".woff2", ".ttf", ".eot", ".otf",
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


async def save_page(session: AsyncStealthySession, url: str, out_dir: Path,
                    used_names: dict[str, str],
                    restart: bool = False) -> list[str] | None:
    """Fetch one URL and save its HTML.

    Returns the in-scope links it contains, or ``None`` when the page could not
    be fetched or is not HTML (so the caller knows nothing was saved). A page
    already on disk is re-read instead of re-fetched, unless ``restart`` forces
    a fresh copy.
    """
    path = page_file(url, out_dir, used_names)

    if not restart and path.exists():
        links = extract_links(path.read_bytes(), url)
        print(f"    reuse {path.name} -> {len(links)} links")
        return links

    try:
        page = await session.fetch(url)
    except Exception as exc:
        print(f"    ! {url} ({type(exc).__name__}: {exc})")
        return None

    content_type = str(page.headers.get("content-type", "")).lower()
    if "html" not in content_type:
        return None

    path.write_bytes(page.body)
    links = extract_links(page.body, url)
    print(f"    saved {path.name} ({page.status}) -> {len(links)} links")
    return links


async def crawl_host(session: AsyncStealthySession, seed: str, root: Path,
                     max_pages: int, restart: bool = False) -> tuple[int, bool]:
    """Breadth-first crawl of one hostname.

    Returns ``(pages accounted for, was skipped)``. Progress is written after
    every page, so an interrupt loses at most the page in flight. Existing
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
    if state is not None and state.get("done"):
        print(f"  {host}: already done, skipping")
        return int(state.get("saved", 0)), True
    if not restart and state is None and has_pages(out_dir):
        print(f"  {host}: pages present but no state, rebuilding progress "
              f"from saved HTML")

    if state is None:
        queue = [normalize(seed)]
        seen: set[str] = set()
        used_names: dict[str, str] = {}
        saved = 0
    else:
        queue = [u for u in state.get("queue", []) if isinstance(u, str)]
        seen = {u for u in state.get("seen", []) if isinstance(u, str)}
        used_names = {k: v for k, v in state.get("used_names", {}).items()}
        saved = int(state.get("saved", 0))
        print(f"  {host}: resuming ({len(queue)} queued, {saved} saved)")

    # Persist the initial frontier before the first network request, too.
    # An interruption on a new/recovered host can then always resume.
    save_state(out_dir, {
        "host": host,
        "seed": seed,
        "done": False,
        "queue": queue,
        "seen": sorted(seen),
        "used_names": used_names,
        "saved": saved,
    })

    while queue and saved < max_pages:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)

        links = await save_page(session, url, out_dir, used_names,
                                restart=restart)
        if links is not None:
            saved += 1
            for link in links:
                if link not in seen:
                    queue.append(link)

        save_state(out_dir, {
            "host": host,
            "seed": seed,
            "done": False,
            "queue": queue,
            "seen": sorted(seen),
            "used_names": used_names,
            "saved": saved,
        })
        await asyncio.sleep(REQUEST_DELAY)

    # "done" means the frontier ran out, not that the page cap was reached:
    # a host stopped at the cap keeps its queue and can be deepened later.
    finished = not queue
    save_state(out_dir, {
        "host": host,
        "seed": seed,
        "done": finished,
        "queue": queue,
        "seen": sorted(seen),
        "used_names": used_names,
        "saved": saved,
    })
    tag = "complete" if finished else f"capped at {max_pages} pages"
    print(f"  {host}: {saved} page(s), {tag} -> {out_dir}")
    return saved, False


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--urls", default=str(HERE / "full_urls.json"),
                        help="JSON file with the seed URLs")
    parser.add_argument("--output", default=str(HERE.parent / "data"),
                        help="root output folder (default: <repo>/data)")
    parser.add_argument("--limit", type=int, default=MAX_PAGES_PER_HOST,
                        help=f"max pages per host (default {MAX_PAGES_PER_HOST})")
    parser.add_argument("--sites", type=int, default=0,
                        help="only crawl the first N seeds (0 = all)")
    parser.add_argument("--restart", action="store_true",
                        help="ignore saved state and existing pages, re-crawling "
                             "every host from its seed and fetching fresh copies")
    args = parser.parse_args()

    seeds = json.loads(Path(args.urls).read_text())
    if args.sites:
        seeds = seeds[: args.sites]
    root = Path(args.output).resolve()
    root.mkdir(parents=True, exist_ok=True)

    mode = "restart" if args.restart else "resume"
    print(f"crawling {len(seeds)} seed(s) into {root} ({mode} mode)")

    total = 0
    skipped = 0
    async with AsyncStealthySession(
        headless=True,
        timeout=FETCH_TIMEOUT,
        network_idle=True,
        disable_resources=True,
        solve_cloudflare=False,
    ) as session:
        for index, seed in enumerate(seeds, start=1):
            print(f"[{index}/{len(seeds)}] {seed}")
            try:
                count, was_skipped = await crawl_host(
                    session, seed, root, args.limit, restart=args.restart,
                )
            except Exception as exc:  # one bad host shouldn't stop the run
                print(f"  failed ({type(exc).__name__}: {exc})")
                continue
            total += count
            skipped += was_skipped

    print(f"done: {total} page(s) accounted for under {root}; "
          f"{skipped} host(s) skipped as already complete")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\ninterrupted - progress saved; re-run to resume")
