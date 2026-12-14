# PostgreSQL import

Use PostgreSQL 18 with UTF-8 encoding. Point the importer at the results
directory containing `data/`. Keep the crawl files fixed while the import
runs.

From the repository root, install the dependencies and import the first
snapshot into a database without an `oukd` schema.

```bash
python -m pip install -r postgres/requirements.txt
python postgres/import_snapshot.py --init-schema --results /path/to/results --snapshot crawl-release
```

Set `DATABASE_URL` in the environment or the repository's `.env` file.
Omit `--init-schema` for later snapshots and give each snapshot a unique
name.

PostgreSQL stores the crawl bytes and their file manifest in
`oukd.raw_file_bytes` and `oukd.raw_files`. Parsed crawl checkpoints
are available in `oukd.crawl_states`. The importer checks file sizes and
SHA-256 digests before committing the snapshot. It accepts individual
crawl files up to 512 MiB.

The indexer exports are generated outputs. This import leaves the inventory,
corpus, and audit tables empty for a separate indexing step. Use
`oukd.v_snapshot_counts` to check the number of files imported.
