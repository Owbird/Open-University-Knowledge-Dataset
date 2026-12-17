#!/usr/bin/env python3
"""Export a PostgreSQL corpus to Parquet and a small CSV preview."""
import argparse
import csv
import hashlib
import json
import sys
import tempfile
from itertools import islice
from pathlib import Path


PUBLIC_SOURCE_FIELDS = (
    'institution', 'institution_domain', 'domain', 'source_url', 'html_sha256',
)


def public_record(record):
    """Keep public provenance without inventory paths or extraction diagnostics."""
    record = {key: value for key, value in record.items()
              if key not in {'local_path', 'flags', 'url_status', 'content_selection'}}
    if 'sources' in record:
        record['sources'] = [
            {key: source[key] for key in PUBLIC_SOURCE_FIELDS if key in source}
            for source in record['sources']
        ]
    return record


def positive_int(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('must be at least 1')
    return number


def release_readme(count, sample_count, columns, snapshot=None, version=None, doi=None):
    fields = '\n'.join(f'| `{field.name}` | `{field.type}` |' for field in columns)
    metadata = f'| Documents | {count:,} |\n| Author | Obed Druye Acheampong Forkuo |\n| ORCID | 0009-0009-6741-7752 |'
    if snapshot:
        metadata += f'\n| Snapshot | {snapshot} |'
    if version:
        metadata += f'\n| Version | {version} |'
    if doi:
        metadata += f'\n| DOI (verify publication status) | {doi} |'
    citation = f'Forkuo, Obed Druye Acheampong. Open University Knowledge Dataset (OUKD).'
    if snapshot:
        citation += f' Snapshot: {snapshot}.'
    if version:
        citation += f' Version {version}.'
    if doi:
        citation += f' https://doi.org/{doi}'
    return f'''# Open University Knowledge Dataset (OUKD)

Public web content collected from Ghanaian university websites, extracted from
HTML and deduplicated by whitespace-normalized text.

The dataset can be used independently of the associated research paper for
information retrieval, NLP, RAG and higher education web research.

## Dataset information

| Attribute | Value |
| --- | --- |
{metadata}

## Files

| File | Contents |
| --- | --- |
| `corpus.parquet` | {count:,} documents, compressed with Zstandard |
| `sample.csv` | First {sample_count} documents, with full text and the same columns |
| `README.md` | Release format and usage |
| `SHA256SUMS` | File integrity checksums |

## Schema

| Column | Parquet type |
| --- | --- |
{fields}

`text` contains extracted page content; `title` contains the page title.
`document_id` identifies a corpus document. Top-level institution, domain, and
source URL metadata describe the first source of a merged document.
`character_count` and `word_count` describe the extracted text.
`html_sha256` hashes the first source HTML; `text_sha256` hashes whitespace-normalized text.

`tables` and `sources` are JSON-encoded strings in both formats. Tables retain
captions, cell metadata, and source table HTML. Sources describe the primary page
and any pages merged because their normalized text matched. Each source retains
only available institution, institution domain, domain, source URL, and HTML hash
fields. Internal inventory paths and extraction diagnostics are omitted.

`duplicate_text_of` is retained for duplicate relationships when supplied by the
corpus. The current extractor merges duplicate records and leaves this field empty.
`local_path`, `flags`, `url_status`, and `content_selection` are excluded from
release records. Row order matches the
input corpus; the CSV is a deterministic preview, not a representative sample.

## Load the data

```bash
python -m pip install pandas pyarrow
```

```python
import pandas as pd

df = pd.read_parquet("corpus.parquet")
print(df.shape)
print(df.head())
```

Read `sample.csv` with a CSV parser: full text may contain embedded newlines.

## Integrity verification

```bash
sha256sum -c SHA256SUMS
```

## Associated paper

*OUKD: A Reproducible Framework and Web Corpus for Higher Education.*
The paper describes the methodology and evaluation; it is not required to use
the dataset.

## Source code

https://github.com/Owbird/Open-University-Knowledge-Dataset

## Licence and third-party rights

Release licensing is pending final review. Original dataset documentation,
structure and metadata are distinct from extracted third-party website content.
Public accessibility does not imply permission to redistribute or reuse that
content. Third-party copyright and applicable usage conditions remain in effect.
Users should review source rights and applicable privacy obligations before reuse.

## Citation

{citation}

## Limitations

Extraction does not execute JavaScript or external CSS. Some pages may contain
navigation, incomplete content, or extraction errors. Source websites may change after collection.
'''


def build_release(documents, output_dir, sample_rows=5, batch_size=1000, snapshot=None, version=None, doi=None):
    import pyarrow as pa
    import pyarrow.parquet as pq

    rows = (
        {key: json.dumps(value, ensure_ascii=False) if isinstance(value, (list, dict)) else value
         for key, value in public_record(record).items()}
        for record in documents
    )
    first = next(rows, None)
    if first is None:
        raise ValueError('Snapshot corpus contains no documents')
    schema = pa.Table.from_pylist([first]).schema
    columns = schema.names
    output_dir.mkdir(parents=True, exist_ok=True)
    count = 0
    # Build all artifacts before replacing any existing release files.
    with tempfile.TemporaryDirectory(prefix='.build-release-', dir=output_dir) as temporary:
        staging = Path(temporary)
        with pq.ParquetWriter(staging / 'corpus.parquet', schema, compression='zstd') as writer, \
                (staging / 'sample.csv').open('w', encoding='utf-8', newline='') as preview:
            csv_writer = csv.DictWriter(preview, fieldnames=columns)
            csv_writer.writeheader()
            batch = [first]
            while batch:
                for record in batch:
                    if record.keys() != first.keys():
                        raise ValueError(f'Document {count + 1}: fields differ from the first document')
                    if count < sample_rows:
                        csv_writer.writerow(record)
                    count += 1
                writer.write_table(pa.Table.from_pylist(batch, schema=schema))
                batch = list(islice(rows, batch_size))
        (staging / 'README.md').write_text(
            release_readme(count, min(count, sample_rows), schema, snapshot, version, doi), encoding='utf-8')
        names = ('corpus.parquet', 'sample.csv', 'README.md')
        with (staging / 'SHA256SUMS').open('w', encoding='utf-8') as checksums:
            for name in names:
                with (staging / name).open('rb') as source:
                    digest = hashlib.file_digest(source, 'sha256').hexdigest()
                checksums.write(f'{digest}  {name}\n')
        for name in (*names, 'SHA256SUMS'):
            (staging / name).replace(output_dir / name)
    return count


def main():
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--snapshot', help='PostgreSQL snapshot name')
    parser.add_argument('--output-dir', type=Path, default=root / 'release')
    parser.add_argument('--version', help='Release version')
    parser.add_argument('--doi', help='Release-specific DOI')
    parser.add_argument('--sample-rows', type=positive_int, default=5)
    parser.add_argument('--batch-size', type=positive_int, default=1000)
    args = parser.parse_args()
    try:
        from postgres.crawl_store import open_snapshot

        with open_snapshot(args.snapshot) as store, store.document_rows() as documents:
            count = build_release(documents, args.output_dir, args.sample_rows, args.batch_size, args.snapshot, args.version, args.doi)
    except ImportError:
        parser.exit(1, 'Install release dependencies: python -m pip install -r requirements.txt\n')
    except (OSError, ValueError) as error:
        parser.exit(1, f'Error: {error}\n')
    print(f'Saved {count:,} documents to {args.output_dir / "corpus.parquet"}')
    print(f'Saved {min(count, args.sample_rows)} sample rows to {args.output_dir / "sample.csv"}')
    print(f'Saved release documentation to {args.output_dir / "README.md"}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
