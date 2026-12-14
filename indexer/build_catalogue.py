#!/usr/bin/env python3
"""Build a file inventory with recorded source URLs and duplicate hashes."""
import argparse
import csv
import json
import sys
import tempfile
from collections import Counter
from pathlib import Path

INSTITUTIONS = {
    'ug.edu.gh': 'University of Ghana',
    'ucc.edu.gh': 'University of Cape Coast',
    'knust.edu.gh': 'Kwame Nkrumah University of Science and Technology',
    'uew.edu.gh': 'University of Education, Winneba',
    'uds.edu.gh': 'University for Development Studies',
    'uenr.edu.gh': 'University of Energy and Natural Resources',
    'umat.edu.gh': 'University of Mines and Technology',
    'uhas.edu.gh': 'University of Health and Allied Sciences',
    'upsa.edu.gh': 'University of Professional Studies, Accra',
    'gimpa.edu.gh': 'Ghana Institute of Management and Public Administration',
    'gctu.edu.gh': 'Ghana Communication Technology University',
    'aamusted.edu.gh': 'Akenten Appiah-Menka University of Skills Training and Entrepreneurial Development',
    'acity.edu.gh': 'Academic City University',
    'ashesi.edu.gh': 'Ashesi University',
    'vvu.edu.gh': 'Valley View University',

    'ait.edu.gh': 'Accra Institute of Technology',
    'anu.edu.gh': 'All Nations University',
    'atu.edu.gh': 'Accra Technical University',
    'bolgatu.edu.gh': 'Bolgatanga Technical University',
    'cctu.edu.gh': 'Cape Coast Technical University',
    'dhltu.edu.gh': 'Dr. Hilla Limann Technical University',
    'tatu.edu.gh': 'Tamale Technical University',
    'central.edu.gh': 'Central University',
    'cktutas.edu.gh': 'C. K. Tedam University of Technology and Applied Sciences',
    'cug.edu.gh': 'Catholic University of Ghana',
    'ensign.edu.gh': 'Ensign Global University',
    'gbuc.edu.gh': 'Ghana Baptist University College',
    'gcuc.edu.gh': 'Garden City University',
    'gij.edu.gh': 'University of Media, Arts and Communication - Institute of Journalism',
    'gil.edu.gh': 'University of Media, Arts and Communication - Institute of Languages',
    'htu.edu.gh': 'Ho Technical University',
    'iug.edu.gh': 'Islamic University College, Ghana',
    'kaafuni.edu.gh': 'KAAF University',
    'kstu.edu.gh': 'Kumasi Technical University',
    'ktu.edu.gh': 'Koforidua Technical University',
    'mug.edu.gh': 'Methodist University Ghana',
    'nafti.edu.gh': 'University of Media, Arts and Communication - Institute of Film and Television',
    'pentvars.edu.gh': 'Pentecost University',
    'presbyuniversity.edu.gh': 'Presbyterian University, Ghana',
    'rmu.edu.gh': 'Regional Maritime University',
    'stu.edu.gh': 'Sunyani Technical University',
    'ttu.edu.gh': 'Takoradi Technical University',
    'ubids.edu.gh': 'Simon Diedong Dombo University of Business and Integrated Development Studies',
    'uesd.edu.gh': 'University of Environment and Sustainable Development',
    'wiuc-ghana.edu.gh': 'Wisconsin International University College, Ghana',
}
FIELDS = ['institution', 'institution_domain', 'domain', 'source_url',
          'url_status', 'local_path', 'file_type', 'size_bytes', 'sha256',
          'duplicate_of', 'error']


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    script_dir = Path(__file__).resolve().parent
    parser.add_argument('-o', '--output', default=script_dir / 'inventory.csv',
                        type=Path, help='Default: inventory.csv beside this script')
    parser.add_argument('--institutions', type=Path)
    parser.add_argument('--url-map', type=Path)
    parser.add_argument('--snapshot', help='Read a PostgreSQL crawl snapshot')
    args = parser.parse_args()
    sys.path.insert(0, str(script_dir.parent))
    from postgres.crawl_store import open_snapshot

    with open_snapshot(args.snapshot) as store:
        return build_catalogue(args, parser, store)


def build_catalogue(args, parser, store):
    mapping = dict(INSTITUTIONS)
    if args.institutions:
        extra = json.loads(args.institutions.read_text(encoding='utf-8'))
        if not isinstance(extra, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in extra.items()):
            parser.error('Institution mapping must be a JSON object of domain: name strings')
        mapping.update({k.lower().strip('.'): v for k, v in extra.items()})
    domains = sorted(mapping, key=len, reverse=True)
    urls = {}
    if args.url_map:
        with args.url_map.open(encoding='utf-8-sig', newline='') as stream:
            reader = csv.DictReader(stream)
            if not {'local_path', 'source_url'} <= set(reader.fieldnames or []):
                parser.error('URL map requires local_path and source_url columns')
            for row in reader:
                key, url = row['local_path'].strip(), row['source_url'].strip()
                if key in urls and urls[key] != url:
                    parser.error(f'Conflicting source URLs for {key}')
                urls[key] = url
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    def eligible_name(path):
        return (path.name not in {'.crawl_state.json', '.crawl_state.json.tmp', '.crawl.lock'}
                and not path.name.endswith(('.download.tmp', '.merge.tmp')))

    seen, unknown, counts = {}, Counter(), Counter()

    def state_names(directory):
        state_file = directory / '.crawl_state.json'
        try:
            raw = store.read(state_file.as_posix())
            state = json.loads(raw) if raw is not None else {}
            names = state.get('used_names', {})
            if not isinstance(names, dict):
                raise ValueError('used_names must be an object')
            return {k: v for k, v in names.items() if isinstance(k, str) and isinstance(v, str)}
        except (OSError, ValueError, AttributeError) as error:
            counts['state_errors'] += 1
            print(f'Cannot read URL mapping {state_file}: {error}', file=sys.stderr)
            return {}

    files = (
        (Path(relative), size, fingerprint)
        for relative, size, fingerprint in store.inventory_files()
        if eligible_name(Path(relative))
    )
    previous_directory = None
    with tempfile.TemporaryDirectory(prefix='.catalogue-', dir=output.parent) as staging:
        temporary = Path(staging) / output.name
        with (store.rebuild_inventory(FIELDS) as save,
              temporary.open('w', encoding='utf-8', newline='') as stream):
            writer = csv.DictWriter(stream, fieldnames=FIELDS)
            writer.writeheader()
            for relative, size, fingerprint in files:
                if relative.parent != previous_directory:
                    previous_directory = relative.parent
                    state_urls = state_names(previous_directory)
                domain = relative.parts[0].lower() if len(relative.parts) > 1 else ''
                institution_domain = next((d for d in domains if domain == d or domain.endswith('.' + d)), '')
                local = (Path('data') / relative).as_posix()
                override_url = urls.get(local, '')
                url = override_url or state_urls.get(relative.name, '')
                url_status = ('crawl_metadata' if override_url else
                              'crawl_state' if url else 'unresolved')
                record = dict.fromkeys(FIELDS, '')
                record.update(institution=mapping.get(institution_domain, ''),
                              institution_domain=institution_domain, domain=domain,
                              source_url=url, url_status=url_status,
                              local_path=local, file_type=relative.suffix.lower().lstrip('.') or 'unknown')
                try:
                    if size is None or fingerprint is None:
                        raise OSError('Missing archived file size or SHA-256 digest')
                    record.update(size_bytes=size, sha256=fingerprint,
                                  duplicate_of=seen.get(fingerprint, ''))
                    seen.setdefault(fingerprint, local)
                    counts['duplicates'] += bool(record['duplicate_of'])
                except OSError as error:
                    record['error'] = str(error)
                    counts['file_errors'] += 1
                if not institution_domain:
                    unknown[domain or '(files outside hostname folders)'] += 1
                counts['files'] += 1
                counts['urls_resolved'] += bool(url)
                writer.writerow(record)
                save({field: str(record[field]) for field in FIELDS})
                if counts['files'] % 1000 == 0:
                    print(f"Scanned {counts['files']:,} files", file=sys.stderr)
            if counts['file_errors'] or counts['state_errors']:
                raise ValueError('Inventory rebuild failed because archived file metadata could not be read')
        temporary.replace(output)
    print(f"Saved {counts['files']:,} rows to {output}")
    print(f"Exact duplicates: {counts['duplicates']:,}; URLs resolved: {counts['urls_resolved']:,}")
    print(f"Read errors: {counts['file_errors']:,}; state errors: {counts['state_errors']:,}")
    if unknown:
        print('Unmapped domains (add them with --institutions):')
        for domain, count in sorted(unknown.items()):
            print(f'  {domain}: {count:,} files')
    return 0


if __name__ == '__main__':
    sys.exit(main())

