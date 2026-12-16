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

**Requirements:** Python 3.12, PostgreSQL 18, and Git.

From the repository root:

```bash
python3 -m venv venv
source venv/bin/activate
python -m pip install -r crawler/requirements.txt -r requirements.txt
python -m pip install beautifulsoup4
```

The Lightpanda package provides the browser binary, so a separate Chromium installation is not required.

## PostgreSQL pipeline

Set `DATABASE_URL` in the environment or repository `.env`. The crawler
requirements include the PostgreSQL dependencies. To initialise the schema
and import an existing crawl, follow the
[import instructions](postgres/README.md).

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
PYTHON=crawler/venv/bin/python ./run_pipeline.sh crawl-2026-12
```

Each stage uses the same PostgreSQL snapshot. Intermediate exports are isolated by snapshot under `release/`; the next stage reads from PostgreSQL, not these files. The runner stops if any stage fails.

### 1. Discover university websites

Configure the target institutions in `crawler/seed.csv`, then run:

```bash
python crawler/find_subdomains.py
```

Discovered URLs and discovery progress are saved in the PostgreSQL snapshot.

### 2. Crawl web pages

```bash
python crawler/crawl.py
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
python indexer/build_catalogue.py
```

Generates `indexer/inventory.csv`, containing file metadata, institution mappings, URL information, and content hashes.

### 4. Generate the corpus

```bash
python indexer/build_corpus.py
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
python build_release.py
```

This command reads the PostgreSQL corpus and generates the release files
under `release/`. Check crawl progress with `python crawler/monitor.py --once`.

## Data Access and Usage

The public dataset is distributed in **Apache Parquet format** with ZSTD compression. It contains **149,457 documents** and **17 fields**, organized as follows:

- **Content:** `title`, `text`, `tables`
- **Provenance:** `institution`, `institution_domain`, `domain`, `source_url`, `sources`
- **Metadata:** `document_id`, `url_status`, `encoding`, `content_selection`
- **Quality:** `word_count`, `character_count`
- **Deduplication:** `html_sha256`, `text_sha256`, `duplicate_text_of`

Each record represents an extracted university web document, retaining its textual content, source information, and associated metadata.

The release includes:

| File | Description |
| --- | --- |
| `corpus.parquet` | Full dataset containing 149,457 documents |
| `sample.csv` | Five sample records for quick inspection |

The corpus builder generates `indexer/corpus.jsonl` as an export. The public release is generated from PostgreSQL in Parquet format.

## Data Access and Usage

The Open University Knowledge Dataset (OUKD) is distributed through **Kaggle** for research, analysis, and information retrieval experiments.

**Dataset:** [Download OUKD on Kaggle](#)

### Available Files

| File | Description |
| --- | --- |
| `corpus.parquet` | Complete corpus of 149,457 documents, compressed with ZSTD |
| `sample.csv` | Five sample records for quick inspection |

The dataset can be loaded using Python and Pandas:

```python
import pandas as pd

df = pd.read_parquet("corpus.parquet")
print(df.shape)
print(df.head())
```

## RAG Demo

The repository includes an exploratory notebook at [`rag/rag.ipynb`](rag/rag.ipynb), demonstrating how the corpus can support natural-language question answering.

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

## Contributing

Contributions, bug reports, and suggestions are welcome.
