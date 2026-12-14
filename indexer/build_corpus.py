#!/usr/bin/env python3
"""Extract downloaded HTML into a full-text JSONL corpus."""
import argparse
import hashlib
import json
import re
import sys
import tempfile
from collections import Counter
from pathlib import Path, PurePosixPath
from datetime import datetime



def normalize(text):
    return re.sub(r'\s+', ' ', text).strip()


FAILED = re.compile(r'\b(?:404|403|500|502|503|page not found|access denied|forbidden|'
                    r'internal server error|service unavailable|log[ -]?in|sign[ -]?in)\b', re.I)
EMPTY = re.compile(r'^(?:no (?:results|records|items|entries)(?: found)?|nothing found|'
                   r'sorry,? no results)(?:[.! :].*)?$', re.I)
DEFAULTS = ('just another wordpress site', 'welcome to wordpress',
            'this is your first post', 'hello world!')


def analyze_page(raw):
    from bs4 import BeautifulSoup, Comment, NavigableString
    soup = BeautifulSoup(raw, 'html.parser')
    title = normalize(soup.title.get_text(' ', strip=True)) if soup.title else ''
    encoding = soup.original_encoding or ''
    for comment in soup.find_all(string=lambda value: isinstance(value, Comment)):
        comment.extract()
    for node in list(soup.find_all(['script', 'style', 'noscript', 'template', 'nav',
                                  'footer', 'button', 'input', 'select', 'textarea'])):
        node.decompose()
    clutter = re.compile(r'(?:^|[\s_-])(?:cookie(?:s|[-_]banner|[-_]consent)?|'
                         r'navbar|navigation|site-footer|menu-toggle|site-title|site-branding|'
                         r'related-posts|related-stories|related-articles)(?:$|[\s_-])', re.I)
    for node in list(soup.find_all(True)):
        if node.attrs is None:
            continue
        identity = ' '.join([node.get('id', ''), *node.get('class', [])])
        if (node.get('role') in {'navigation', 'contentinfo'} or clutter.search(identity)
                or node.has_attr('hidden') or node.get('aria-hidden') == 'true'):
            node.decompose()
    body = soup.body or soup
    flags = []
    roots = []
    selection = 'body_fallback'
    for selector in ('main, [role="main"]',
                     '#main-content, #maincontent, #content, .main-content, .entry-content, .post-content',
                     'article'):
        candidates = body.select(selector)
        candidates = [node for node in candidates if normalize(node.get_text(' ', strip=True))]
        if candidates:
            candidate_ids = {id(node) for node in candidates}
            roots = [node for node in candidates
                     if not any(id(parent) in candidate_ids for parent in node.parents)]
            selection = selector
            break
    if not roots:
        roots = [body]
        flags.append('review_main_content_fallback')
    elif len(roots) > 1:
        flags.append('review_multiple_content_regions')

    tables = []
    def table_record(table):
        rows = [row for row in table.find_all('tr') if row.find_parent('table') is table]
        cells = []
        for row_index, row in enumerate(rows):
            for cell in row.find_all(['th', 'td'], recursive=False):
                cells.append({
                    'row': row_index, 'type': cell.name,
                    'text': normalize(cell.get_text(' ', strip=True)),
                    'attributes': {key: cell[key] for key in
                                   ('id', 'rowspan', 'colspan', 'scope', 'headers', 'abbr') if key in cell.attrs},
                })
        caption = table.find('caption', recursive=False)
        record = {'caption': caption.get_text(' ', strip=True) if caption else '',
                  'cells': cells, 'html': str(table)}
        tables.append(record)
        return record

    def render(node):
        if isinstance(node, Comment):
            return ''
        if isinstance(node, NavigableString):
            return str(node)
        if node.name == 'table':
            record = table_record(node)
            complex_table = bool(node.find('table') or node.select('[rowspan], [colspan], [headers], [scope]'))
            if complex_table:
                return '\n' + record['html'] + '\n'
            rows = [row for row in node.find_all('tr') if row.find_parent('table') is node]
            caption = record['caption'] + '\n' if record['caption'] else ''
            return '\n' + caption + '\n'.join(
                ' | '.join(normalize(cell.get_text(' ', strip=True))
                           for cell in row.find_all(['th', 'td'], recursive=False)) for row in rows) + '\n'
        content = ''.join(render(child) for child in node.children)
        if node.name == 'li':
            return '\n- ' + content.strip() + '\n'
        if node.name == 'br':
            return '\n'
        if node.name in {'p', 'div', 'section', 'article', 'main', 'header',
                         'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'dl', 'dt', 'dd'}:
            return '\n' + content + '\n'
        return content
    text = '\n'.join(normalize(line) for root in roots
                     for line in render(root).splitlines() if normalize(line))
    visible = '\n'.join(root.get_text('\n', strip=True) for root in roots)
    lines = [normalize(line) for line in visible.splitlines() if normalize(line)]
    headings = [normalize(h.get_text(' ', strip=True)) for h in body.find_all(['h1', 'h2'])]
    def useful(value):
        value = normalize(value)
        lower = value.lower()
        return (not FAILED.search(value) and not EMPTY.match(value)
                and not any(signal in lower for signal in DEFAULTS)
                and not re.search(r'password|username|remember me|edit or delete it|start writing', lower))
    paragraphs = [node for root in roots for node in root.find_all(['p', 'dd'])]
    prose = any(len(node.get_text(' ', strip=True).split()) >= 8
                and useful(node.get_text(' ', strip=True)) for node in paragraphs)
    contact = any(re.search(r'[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?:phone|telephone|tel)\s*:\s*\+?\d', line, re.I)
                  and useful(line) for line in lines)
    entries = [node for root in roots for node in root.select(
        '.result, .search-result, .record, .programme, .program, li')
        if useful(node.get_text(' ', strip=True)) and normalize(node.get_text(' ', strip=True))]
    table_content = any(len(table['cells']) >= 2 and any(
        cell['type'] == 'td' and cell['text'] and useful(cell['text']) for cell in table['cells'])
        for table in tables)
    substantive = prose or contact or bool(entries) or table_content
    failed_heading = bool(FAILED.search(title) or any(FAILED.search(h) for h in headings))
    failed_body = bool(FAILED.search(visible))
    defaults = [signal for signal in DEFAULTS if signal in visible.lower()]
    empty = any(EMPTY.match(line) for line in lines)
    reason = ''
    if not text:
        reason = 'empty_text'
    elif not substantive:
        if failed_heading and failed_body:
            reason = 'failed_page'
        elif len(defaults) >= 2:
            reason = 'placeholder'
        elif empty and not entries:
            reason = 'empty_results'
        else:
            flags.append('review_low_content')
    if not reason and (failed_heading or failed_body or defaults or empty):
        flags.append('review_mixed_exclusion_signals')
    if any(table['cells'] and not any(cell['type'] == 'th' or cell['attributes'].get('headers')
                                     for cell in table['cells']) for table in tables):
        flags.append('review_table_headers_unspecified')
    return {'title': title, 'text': text, 'encoding': encoding, 'exclusion': reason,
            'flags': flags, 'tables': tables, 'content_selection': selection,
            'evidence': {'failed_heading': failed_heading, 'failed_body': failed_body,
                         'default_signals': defaults, 'empty_results_message': empty,
                         'substantive_content': bool(substantive)}}


def clean_page(raw):
    page = analyze_page(raw)
    return page['title'], page['text'], page['encoding'], page['exclusion']


def extract(raw):
    return clean_page(raw)[:3]


def main():
    here = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--output', type=Path, default=here / 'corpus.jsonl')
    parser.add_argument('--snapshot', help='Read and index a PostgreSQL crawl snapshot')
    args = parser.parse_args()
    sys.path.insert(0, str(here.parent))
    from postgres.crawl_store import open_snapshot

    with open_snapshot(args.snapshot) as store:
        return build_corpus(args, parser, store)


def build_corpus(args, parser, store):
    try:
        import bs4  # noqa: F401
    except ImportError:
        parser.error('Missing dependency. Run: pip install beautifulsoup4')
    output = args.output.resolve()
    errors = output.with_name(output.stem + '_errors.jsonl')
    summary = output.with_name(output.stem + '_summary.json')
    audit = output.with_name(output.stem + '_audit.jsonl')
    destinations = [output, errors, summary, audit]
    output.parent.mkdir(parents=True, exist_ok=True)
    counts, institutions, seen = Counter(), Counter(), {}
    with tempfile.TemporaryDirectory(prefix='.corpus-', dir=output.parent) as staging:
        temps = [Path(staging) / path.name for path in destinations]
        with store.rebuild_corpus() as (save_document, save_audit, save_error):
            with store.inventory_rows() as (total_rows, reader), \
                 temps[0].open('w', encoding='utf-8') as target, \
                 temps[1].open('w', encoding='utf-8') as error_log, \
                 temps[3].open('w', encoding='utf-8') as audit_log:
                for row_number, row in enumerate(reader, 2):
                    counts['inventory_rows'] += 1
                    if counts['inventory_rows'] % 50 == 0:
                        print(f"[{datetime.now()}] Processed {counts['inventory_rows']:,}/{total_rows:,} inventory rows", file=sys.stderr)
                    local = row.get('local_path') or ''
                    suffix = Path(local).suffix.lower()
                    if suffix not in {'.html', '.htm', '.xhtml'}:
                        counts['skipped_non_html'] += 1
                        continue
                    try:
                        if not local.strip():
                            raise ValueError('Empty local_path')
                        relative = PurePosixPath(local).relative_to('data')
                        raw = store.read(relative.as_posix())
                        if raw is None:
                            raise FileNotFoundError(local)
                        if hashlib.sha256(raw).hexdigest() != row['sha256']:
                            raise ValueError('Archived file changed after the inventory was generated')
                        page = analyze_page(raw)
                        title, text, encoding = page['title'], page['text'], page['encoding']
                        reference = dict(row)
                        reference['inventory_row'] = row_number
                        reference['html_sha256'] = hashlib.sha256(raw).hexdigest()
                        reference['cleaning_flags'] = page['flags']
                        if page['exclusion'] or page['flags']:
                            decision = 'excluded' if page['exclusion'] else 'review'
                            audit_record = {
                                'decision': decision, 'reason': page['exclusion'],
                                'flags': page['flags'], 'source': reference, 'title': title,
                                'content_selection': page['content_selection'],
                                'evidence': page['evidence'], 'text_excerpt': text[:1000],
                            }
                            audit_log.write(json.dumps(audit_record, ensure_ascii=False) + '\n')
                            save_audit(audit_record)
                            counts['audit_' + decision] += 1
                        if page['exclusion']:
                            counts['excluded_' + page['exclusion']] += 1
                            continue
                        doc_id = hashlib.sha256(relative.as_posix().encode('utf-8')).hexdigest()
                        text_hash = hashlib.sha256(normalize(text).encode('utf-8')).hexdigest()
                        if text_hash in seen:
                            seen[text_hash]['sources'].append(reference)
                            seen[text_hash]['flags'] = sorted(set(seen[text_hash]['flags'] + page['flags']))
                            counts['duplicate_text_documents'] += 1
                            continue
                        flags = list(page['flags'])
                        if not row.get('source_url'):
                            flags.append('missing_source_url')
                            counts['missing_source_urls'] += 1
                        if not row.get('institution'):
                            flags.append('unknown_institution')
                        record = {
                            'document_id': doc_id,
                            'institution': row.get('institution', ''),
                            'institution_domain': row.get('institution_domain', ''),
                            'domain': row.get('domain', ''),
                            'source_url': row.get('source_url', ''),
                            'url_status': row.get('url_status', 'unresolved'),
                            'local_path': local,
                            'title': title,
                            'text': text,
                            'encoding': encoding,
                            'tables': page['tables'],
                            'content_selection': page['content_selection'],
                            'character_count': len(text),
                            'word_count': len(text.split()),
                            'html_sha256': hashlib.sha256(raw).hexdigest(),
                            'text_sha256': text_hash,
                            'duplicate_text_of': '',
                            'sources': [reference],
                            'flags': flags,
                        }
                        seen[text_hash] = record
                        counts['documents'] += 1
                        counts['words'] += record['word_count']
                        institutions[record['institution'] or '(unknown)'] += 1
                    except Exception as error:
                        counts['errors'] += 1
                        error_record = {'inventory_row': row_number, 'local_path': local,
                                        'error': f'{type(error).__name__}: {error}'}
                        error_log.write(json.dumps(error_record, ensure_ascii=False) + '\n')
                        save_error({'payload': error_record})
                for record in seen.values():
                    target.write(json.dumps(record, ensure_ascii=False) + '\n')
                    save_document(record)
            report = {'counts': dict(counts), 'documents_by_institution': dict(sorted(institutions.items())),
                      'inventory': f'postgres:{store.name}/inventory',
                      'data_directory': f'postgres:{store.name}/raw_files', 'audit_log': str(audit),
                      'extraction': 'Conservative HTML cleaning; main content selection; block/list structure and table HTML/cell metadata preserved; exclusions require corroborating signals; whitespace-normalized deduplication with all sources retained',
                      'limitations': 'JavaScript and external CSS are not executed. Ambiguous pages are retained with review flags and audit records. Header relationships absent from source HTML are not inferred. Top-level metadata describes the first source; sources contains every inventory reference.'}
            temps[2].write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            store.save_summary(report)
        for temp, destination in zip(temps, destinations):
            temp.replace(destination)
    print(f"Saved {counts['documents']:,} documents to {output}")
    print(f"Excluded: {sum(value for key, value in counts.items() if key.startswith('excluded_')):,}; "
          f"duplicates merged: {counts['duplicate_text_documents']:,}; errors: {counts['errors']:,}")
    print(f'Summary: {summary}\nErrors: {errors}\nAudit: {audit}')
    return 1 if counts['errors'] else 0


if __name__ == '__main__':
    sys.exit(main())
