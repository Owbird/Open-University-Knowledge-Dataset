#!/usr/bin/env python3
"""Convert the JSONL corpus to Parquet and a small CSV preview."""
import argparse
import csv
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


def records(path):
    with path.open(encoding='utf-8') as source:
        for line_number, line in enumerate(source, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
                if not isinstance(record, dict) or not record:
                    raise ValueError('expected a nonempty JSON object')
                yield {key: json.dumps(value, ensure_ascii=False)
                       if isinstance(value, (list, dict)) else value
                       for key, value in public_record(record).items()}
            except ValueError as error:
                raise ValueError(f'{path}:{line_number}: {error}') from error


def release_readme(count, sample_count, columns):
    fields = '\n'.join(f'| `{field.name}` | `{field.type}` |' for field in columns)
    return f'''# Open University Knowledge Dataset

Public web content collected from Ghanaian university websites, extracted from
HTML and deduplicated by whitespace-normalized text.

## Files

| File | Contents |
| --- | --- |
| `corpus.parquet` | {count:,} documents, compressed with Zstandard |
| `sample.csv` | First {sample_count} documents, with full text and the same columns |
| `README.md` | Release format and usage |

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
python -m pip install pyarrow
```

```python
import pandas as pd

df = pd.read_parquet("corpus.parquet")
print(df.shape)
print(df.head())
```

Read `sample.csv` with a CSV parser: full text may contain embedded newlines.

## Limitations

Extraction does not execute JavaScript or external CSS. Some pages may contain
navigation, incomplete content, or extraction errors. Source websites may change after collection.
'''


def build_release(corpus, output_dir, sample_rows=5, batch_size=1000):
    import pyarrow as pa
    import pyarrow.parquet as pq

    rows = records(corpus)
    first = next(rows, None)
    if first is None:
        raise ValueError(f'{corpus}: corpus contains no documents')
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
            release_readme(count, min(count, sample_rows), schema), encoding='utf-8')
        for name in ('corpus.parquet', 'sample.csv', 'README.md'):
            (staging / name).replace(output_dir / name)
    return count


def main():
    root = Path(__file__).resolve().parent
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--corpus', type=Path, default=root / 'indexer/corpus.jsonl')
    parser.add_argument('--output-dir', type=Path, default=root / 'release')
    parser.add_argument('--sample-rows', type=positive_int, default=5)
    parser.add_argument('--batch-size', type=positive_int, default=1000)
    args = parser.parse_args()
    try:
        count = build_release(args.corpus, args.output_dir, args.sample_rows, args.batch_size)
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
