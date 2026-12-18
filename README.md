# Open University Knowledge Dataset (OUKD)

A pipeline for collecting publicly accessible web content from Ghanaian universities and transforming downloaded HTML into a structured, deduplicated text corpus for analysis and retrieval applications.

## Dataset Overview

| Metric             |           Value |
| ------------------ | --------------: |
| Documents          |         149,457 |
| Institutions       |              46 |
| Web domains        |           1,344 |
| Unique source URLs |         149,450 |
| Total words        | ~59.76 million |
| Unique text hashes |         149,457 |

The corpus includes extracted text, tables, institutional metadata, source URLs, content hashes, and quality indicators.

## How It Works

![OUKD Data Collection and Processing Pipeline](pipeline.png)

The pipeline consists of three main stages:

- **Discovery:** Identifies university subdomains and accessible web endpoints.
- **Crawling:** Collects HTML pages using Lightpanda through Playwright's CDP client, with checkpointing and recovery.
- **Indexing:** Extracts content, normalizes metadata, preserves tables, identifies duplicates, and produces the corpus.

## Setup

**Requirements:** Python 3.14 (used by the crawler deployment), PostgreSQL 18, Git, and the PostgreSQL command-line client.

From the repository root:

```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install -r crawler/requirements.txt -r indexer/requirements.txt -r requirements.txt
cp .env.example .env
# Edit .env with your own database connection details.
```

The Lightpanda package provides the browser binary, so a separate Chromium installation is not required.

## PostgreSQL pipeline

Set `DATABASE_URL` in the environment or repository `.env`. The crawler
requirements include the PostgreSQL dependencies. To initialise the schema
for a fresh installation, create an empty PostgreSQL database and run the schema once:

```bash
# Set DATABASE_URL to the same connection string as in .env.
psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f postgres/schema.sql
```

For existing crawl archives, follow the [import instructions](postgres/README.md) instead.

The pipeline selects the database's snapshot automatically when there is
exactly one. Use `--snapshot NAME` to select among several snapshots or to
name a new crawl. The catalogue and corpus builder publish their standard
CSV and JSON exports alongside the database records. The release builder
reads the corpus from PostgreSQL and produces Parquet and a CSV preview.

Run the catalogue again after changing the crawl. Rebuilding the catalogue
clears the snapshot's previous corpus and audit records. Run the corpus
builder next to regenerate them.

## Run the Pipeline

For a snapshot with discovered seeds, resume the crawl and run all subsequent stages in order:

```bash
PYTHON=venv/bin/python ./run_pipeline.sh crawl-2026-12
```

Each stage uses the same PostgreSQL snapshot. Intermediate exports are isolated by snapshot under `release/`; the next stage reads from PostgreSQL, not these files. The runner stops if any stage fails.

### 1. Discover university websites

Configure the target institutions in `crawler/seed.csv`, then run:

```bash
python crawler/find_subdomains.py --snapshot crawl-2026-12
```

Discovered URLs and discovery progress are saved in the PostgreSQL snapshot.

### 2. Crawl web pages

```bash
python crawler/crawl.py --snapshot crawl-2026-12
```

HTML response bytes and crawl checkpoints are stored in PostgreSQL.

The crawler follows links within each host, filters crawl traps, retries transient failures, and supports resuming interrupted crawls.

Useful options:

```bash
# Limit the number of sites
python crawler/crawl.py --sites 1

# Retry previously failed downloads
python crawler/crawl.py --recover-failed

# Restart without using checkpoints
python crawler/crawl.py --restart
```

Crawler concurrency and request settings can be adjusted in `crawler/crawl.py`.

### 3. Build the inventory

```bash
python indexer/build_catalogue.py --snapshot crawl-2026-12
```

Generates `indexer/inventory.csv`, containing file metadata, institution mappings, URL information, and content hashes.

### 4. Generate the corpus

```bash
python indexer/build_corpus.py --snapshot crawl-2026-12
```

Extracts textual content from downloaded HTML, preserves table information, deduplicates whitespace-normalized text, and generates the structured corpus.

| Output                        | Description                                                |
| ----------------------------- | ---------------------------------------------------------- |
| `indexer/corpus.jsonl`        | Deduplicated documents with text, metadata, and provenance |
| `indexer/corpus_summary.json` | Corpus statistics and extraction summary                   |
| `indexer/corpus_errors.jsonl` | Extraction errors                                          |
| `indexer/corpus_audit.jsonl`  | Exclusions and quality-review records                      |

### 5. Build the public release

```bash
python build_release.py --snapshot crawl-2026-12
```

This command reads the PostgreSQL corpus and generates the release files
under `release/`. Check crawl progress with `python crawler/monitor.py --once`.

## Data Access and Usage

The published OUKD dataset is available on Zenodo:

- **Version 1.0.0:** [10.5281/zenodo.25306722](https://doi.org/10.5281/zenodo.25306722)
- **All versions:** [10.5281/zenodo.25306721](https://doi.org/10.5281/zenodo.25306721)

| File | Description |
| --- | --- |
| `corpus.parquet` | Full corpus in Apache Parquet format with Zstandard compression |
| `sample.csv` | Small deterministic preview |
| `README.md` | Release-specific metadata, schema, and usage instructions |
| `SHA256SUMS` | File integrity checksums |

The release README is the authoritative schema for its version. The current
release builder omits internal paths and extraction diagnostics
(`local_path`, `flags`, `url_status`, and `content_selection`).
The `tables` and `sources` columns contain JSON-encoded strings.

Download the files from Zenodo, then verify them and load the corpus:

```bash
sha256sum -c SHA256SUMS
python -m pip install pandas pyarrow
```

```python
import pandas as pd
df = pd.read_parquet("corpus.parquet")
print(df.shape)
print(df.head())
```

## RAG Demo

The repository includes an exploratory notebook at [`rag/rag.ipynb`](rag/rag.ipynb), demonstrating how the corpus can support natural-language question answering.

The notebook is an exploratory example from the earlier JSONL/Kaggle workflow; it requires adapting its input and output paths to run with the published Parquet release locally.

The demonstration uses:

- **all-MiniLM-L6-v2** for semantic embeddings and passage retrieval.
- **Qwen2.5-7B-Instruct** for generating answers from retrieved evidence.
- **Source citations** to trace answers back to university webpages.

### Example Query and Response

> **Question:** What are the entry requirements for a PhD in Minerals Engineering at the University of Mines and Technology?

**Generated answer:**

> Applicants must hold a Master's degree or equivalent in earth science or a related discipline from a recognized institution, with evidence of adequate preparation for doctoral research.
> Applicants without a Master's degree may initially register for an MPhil programme and, subject to satisfactory academic performance, be recommended for transfer to the PhD programme.
> Other candidates considered suitable may be required to attend an interview, take an entrance examination, or both.

**Retrieved source used:**

> [Entry Requirement – Doctor of Philosophy, Department of Minerals Engineering, UMaT](https://dmr.umat.edu.gh/admissions/entry-requirement-doctor-of-philosophy-degree-phd-in-minerals-engineering/)

*This example illustrates retrieval and answer generation using OUKD.*

## Limitations

- Coverage varies across institutions and may not include every accessible webpage.
- Extracted documents may contain incomplete content or HTML artifacts.
- Exact-text deduplication does not eliminate all near-duplicates.
- Some source URLs or institution mappings may require review.
- Collected information may become outdated as university websites change.

## Citation

If you use the dataset, cite:

Forkuo, O. D. A. (2026). *Open University Knowledge Dataset (OUKD)* (Version 1.0.0) [Data set]. Zenodo. https://doi.org/10.5281/zenodo.25306722

See [CITATION.cff](CITATION.cff) for machine-readable citation metadata.
For other dataset releases, cite their version-specific DOI.

## License

The source code in this repository is licensed under the [MIT License](LICENSE).
The published dataset version 1.0.0 is listed on Zenodo under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
These licenses are distinct. Extracted third-party website content may remain
subject to copyright, privacy obligations, or other applicable restrictions;
public accessibility does not waive those rights.

## Contributing

Contributions, bug reports, and suggestions are welcome.
