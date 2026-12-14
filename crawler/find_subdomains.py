"""Find live university subdomains with resumable SubdomainX enumeration."""

import argparse
import asyncio
import csv
import sys
import types
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

from url_identity import canonical_host

try:
    from subdomainx.__main__ import SubdomainX
except ImportError as exc:  
    raise SystemExit(
        "SubdomainX is not installed. Run:\n    pip install -r requirements.txt"
    ) from exc


HTTP_CONCURRENCY = 100
HTTP_TIMEOUT = 15
HTTP_ATTEMPTS = 2

def load_domains(path="seed.csv"):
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
    """Disable SubdomainX probes; this script checks HTTP availability."""
    return types.SimpleNamespace(
        domain=domain,
        concurrency=500,
        no_bruteforce=True,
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
    tool = SubdomainX(make_config(domain))
    await tool._passive_phase()
    return set(tool.all_subdomains)


async def live_scheme(session, semaphore, host):
    """Any HTTP status counts as live; prefer HTTPS."""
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
    parser.add_argument("--snapshot", help="PostgreSQL snapshot name")
    parser.add_argument("--restart", action="store_true",
                        help="ignore saved progress and enumerate every domain again")
    parser.add_argument("--domain", action="append",
                        help="enumerate only this domain; append results to the existing URL list")
    args = parser.parse_args()

    domains = sorted({canonical_host(d.strip()) for d in args.domain}
                     if args.domain else load_domains(Path(__file__).with_name("seed.csv")))
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from postgres.crawl_store import open_snapshot

    with open_snapshot(args.snapshot, writable=True) as store:
        await discover(domains, args, store)


async def discover(domains, args, store):
    done, urls = store.discovery_progress()
    if args.restart:
        if args.domain:
            done.difference_update(domains)
        else:
            done, urls = set(), set()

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

        candidates = {domain, f"www.{domain}"}
        for n in found:
            n = n.strip().lower().lstrip("*.")
            if n == domain or n.endswith("." + domain):
                candidates.add(n)

        alive = await check_hosts(candidates)
        existing = {canonical_host(urlparse(url).hostname or "") for url in urls}
        added = 0
        for host in sorted(alive, key=lambda h: (canonical_host(h), h.startswith("www."))):
            key = canonical_host(host)
            if key not in existing:
                urls.add(f"{alive[host]}://{host}")
                existing.add(key)
                added += 1

        print(f"  {len(found)} discovered, {len(alive)} live, {added} added, {len(urls)} urls so far\n")

        done.add(domain)
        store.save_discovery(done, urls)

    store.save_discovery(done, urls)
    print(f"done: {len(urls)} URLs saved in PostgreSQL snapshot {store.name}")


if __name__ == "__main__":
    asyncio.run(main())
