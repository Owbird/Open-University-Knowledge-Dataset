"""Find live subdomains for every university in seed.csv using SubdomainX.

The walk over seed.csv is resumable. Progress is written after every domain to
``subdomains_state.json`` (domains finished, URLs found so far) and the flat
``full_urls.json`` is rewritten in step, so an interrupt never loses a whole run
and a re-run skips the domains already done. Delete the state file, or pass
``--restart``, to enumerate every domain again.
"""

import argparse
import asyncio
import csv
import json
import types
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

try:
    from subdomainx.__main__ import SubdomainX
except ImportError as exc:  
    raise SystemExit(
        "SubdomainX is not installed. Run:\n    pip install -r requirements.txt"
    ) from exc


# How many hostnames to probe at once, and how long to wait per request.
HTTP_CONCURRENCY = 100
HTTP_TIMEOUT = 15
HTTP_ATTEMPTS = 2  # retry a host once to ride out flaky DNS/network

# Per-domain progress, written incrementally so the enumeration can resume.
STATE_FILE = Path(__file__).resolve().parent / "subdomains_state.json"
URLS_FILE = Path(__file__).resolve().parent / "full_urls.json"


def load_progress(path: Path = STATE_FILE) -> tuple[set[str], set[str]]:
    """Return (domains already enumerated, URLs found so far)."""
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set(), set()
    done = {d for d in state.get("done", []) if isinstance(d, str)}
    urls = {u for u in state.get("urls", []) if isinstance(u, str)}
    return done, urls


def save_progress(done: set[str], urls: set[str], path: Path = STATE_FILE) -> None:
    """Atomically persist progress so a crash cannot truncate the state file."""
    state = {
        "done": sorted(done),
        "urls": sorted(urls),
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(path)


def save_urls(urls: set[str], path: Path = URLS_FILE) -> None:
    """Rewrite the flat seed list consumed by crawl.py."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(sorted(urls), indent=2), encoding="utf-8")
    tmp.replace(path)


def load_domains(path="seed.csv"):
    """Read the website column from seed.csv and return the bare domains."""
    domains = set()
    with open(path, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            site = row["website"].strip()
            if site:
                host = urlparse(site).netloc.lower()
                host = host[4:] if host.startswith("www.") else host
                domains.add(host)
    return domains


def make_config(domain):
    """Minimal SubdomainX config for a passive-only run.

    HTTP checking is done by this script, so SubdomainX's own probe/resolve
    passes stay off.
    """
    return types.SimpleNamespace(
        domain=domain,
        concurrency=500,
        no_bruteforce=True,  # passive only: skip DNS brute force
        permutations=False,
        recursive=False,
        probe=False,
        resolve_names=False,
        output=None,
        wordlist=None,
        recursive_depth=2,
        deep=False,
        mutation_rounds=0,
        resolver_backend="auto",
        resolver_validation=True,
    )


async def find_subdomains(domain):
    """Run SubdomainX's passive enumeration phase for one domain."""
    tool = SubdomainX(make_config(domain))
    await tool._passive_phase()
    return set(tool.all_subdomains)


async def live_scheme(session, semaphore, host):
    """Return "https" or "http" if host answers over HTTP(S), else None.

    HTTPS is tried first. A response with any status code means a server is
    listening; connection/TLS/DNS errors fall through to the next scheme.
    """
    async with semaphore:
        for _ in range(HTTP_ATTEMPTS):
            for scheme in ("https", "http"):
                try:
                    async with session.get(
                        f"{scheme}://{host}",
                        allow_redirects=True,
                        ssl=False,
                        timeout=aiohttp.ClientTimeout(total=HTTP_TIMEOUT),
                    ) as resp:
                        return scheme
                except Exception:
                    continue
    return None


async def check_hosts(candidates):
    """Map each candidate hostname to the scheme it answers on (dead ones dropped)."""
    candidates = sorted(candidates)
    if not candidates:
        return {}
    semaphore = asyncio.Semaphore(HTTP_CONCURRENCY)
    connector = aiohttp.TCPConnector(limit=HTTP_CONCURRENCY)
    async with aiohttp.ClientSession(connector=connector) as session:
        schemes = await asyncio.gather(
            *(live_scheme(session, semaphore, host) for host in candidates)
        )
    return {host: scheme for host, scheme in zip(candidates, schemes) if scheme}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restart", action="store_true",
                        help="ignore saved progress and enumerate every domain again")
    args = parser.parse_args()

    domains = sorted(load_domains())
    if args.restart:
        done, urls = set(), set()
    else:
        done, urls = load_progress()

    for index, domain in enumerate(domains, start=1):
        if domain in done:
            print(f"checking {index}/{len(domains)}): {domain} (already done, skipping)")
            continue
        print(f"checking {index}/{len(domains)}): {domain}")

        try:
            found = await find_subdomains(domain)
        except Exception as e:
            print(f"  passive scan failed ({type(e).__name__}: {e})")
            found = set()

        # Main domain plus every syntactically valid subdomain returned.
        candidates = {domain}
        for n in found:
            n = n.strip().lower().lstrip("*.")
            if n.endswith(domain):
                candidates.add(n)

        alive = await check_hosts(candidates)
        for host, scheme in alive.items():
            urls.add(f"{scheme}://{host}")

        print(f"  {len(found)} discovered, {len(alive)} live, {len(urls)} urls so far\n")

        # Persist after every domain: a re-run skips this one and keeps the URLs.
        done.add(domain)
        save_progress(done, urls)
        save_urls(urls)

    save_progress(done, urls)
    save_urls(urls)
    print("done:", len(urls), "urls saved to full_urls.json")


if __name__ == "__main__":
    asyncio.run(main())
