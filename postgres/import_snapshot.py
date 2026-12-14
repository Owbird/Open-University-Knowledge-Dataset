"""Archive a raw crawl in PostgreSQL."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import sys

from dotenv import dotenv_values
import psycopg
from psycopg.types.json import Jsonb


RAW_BATCH_SIZE = 32 * 1024 * 1024


def copy_rows(conn, table, columns, rows):
    with conn.cursor().copy(
        f"COPY oukd.{table} ({', '.join(columns)}) FROM STDIN"
    ) as copy:
        for row in rows:
            copy.write_row(row)


def file_stamp(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def archive_crawl(conn, snapshot, root):
    files, bodies, states = [], [], []
    batch_size = 0
    file_id = 0

    def flush():
        copy_rows(conn, "raw_files",
                  ("snapshot_id", "file_id", "relative_path", "domain_directory",
                   "file_kind", "size_bytes", "sha256", "modified_at"), files)
        copy_rows(conn, "raw_file_bytes", ("snapshot_id", "file_id", "content"), bodies)
        copy_rows(conn, "crawl_states", ("snapshot_id", "file_id", "payload"), states)
        files.clear()
        bodies.clear()
        states.clear()

    for directory, subdirs, names in os.walk(root, onerror=raise_walk_error):
        subdirs.sort()
        if any(Path(directory, name).is_symlink() for name in subdirs):
            raise ValueError("The crawl contains a symlinked directory")
        for name in sorted(names):
            path = Path(directory, name)
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("The crawl contains a non-regular file")
            if info.st_size > 512 * 1024 * 1024:
                raise ValueError("A crawl file exceeds the importer's 512 MiB per-file limit")
            if files and batch_size + info.st_size > RAW_BATCH_SIZE:
                flush()
                batch_size = 0
            content = path.read_bytes()
            if len(content) != info.st_size or file_stamp(path.lstat()) != file_stamp(info):
                raise ValueError("A crawl file changed during archival")

            relative = path.relative_to(root)
            domain = relative.parts[0] if len(relative.parts) > 1 else None
            kind = "crawl_state" if name == ".crawl_state.json" else path.suffix[1:].lower() or "other"
            file_id += 1
            files.append((snapshot, file_id, relative.as_posix(), domain, kind, len(content),
                          sha256(content).hexdigest(),
                          datetime.fromtimestamp(info.st_mtime, timezone.utc)))
            bodies.append((snapshot, file_id, content))
            if kind == "crawl_state":
                states.append((snapshot, file_id, Jsonb(json.loads(content))))
            batch_size += len(content)

    if files:
        flush()
    if not file_id:
        raise ValueError("The data directory is empty")
    return file_id


def raise_walk_error(error):
    raise error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", required=True, type=Path,
                        help="Directory containing data/")
    parser.add_argument("--snapshot", required=True, help="Unique snapshot name")
    parser.add_argument("--init-schema", action="store_true",
                        help="Create the oukd schema before loading the first snapshot")
    parser.add_argument("--env-file", type=Path,
                        default=Path(__file__).resolve().parents[1] / ".env")
    args = parser.parse_args()
    data = args.results.resolve() / "data"
    if not data.is_dir():
        parser.error("--results must contain data/")
    url = os.environ.get("DATABASE_URL") or dotenv_values(args.env_file).get("DATABASE_URL")
    if not url:
        parser.error("Set DATABASE_URL in the environment or the specified .env file")

    phase = "connect"
    try:
        with psycopg.connect(url) as conn:
            if args.init_schema:
                phase = "create schema"
                schema = Path(__file__).with_name("schema.sql")
                conn.execute(schema.read_text(encoding="utf-8"), prepare=False)
            phase = "register snapshot"
            result = conn.execute(
                """INSERT INTO oukd.snapshots (snapshot_name) VALUES (%s)
                   ON CONFLICT (snapshot_name) DO NOTHING RETURNING snapshot_id""",
                (args.snapshot,),
            ).fetchone()
            if result is None:
                raise ValueError("A snapshot with that name already exists")
            snapshot, = result
            phase = "archive crawl files"
            print(phase, file=sys.stderr, flush=True)
            raw_count = archive_crawl(conn, snapshot, data)
            phase = "verify archived crawl files"
            stored, = conn.execute(
                """SELECT count(*) FROM oukd.v_raw_file_integrity
                   WHERE snapshot_id = %s AND size_matches AND sha256_matches""",
                (snapshot,),
            ).fetchone()
            if stored != raw_count:
                raise ValueError("Archived crawl bytes failed size or hash verification")
            phase = "commit snapshot"
    except psycopg.Error as error:
        parser.exit(1, f"Import failed during {phase} "
                       f"({error.sqlstate or type(error).__name__}).\n")
    except (OSError, ValueError, KeyError) as error:
        if isinstance(error, (OSError, UnicodeError, json.JSONDecodeError)):
            parser.exit(1, f"Import failed during {phase} ({type(error).__name__}).\n")
        parser.exit(1, f"Import failed during {phase}: {error}\n")

    print(f"Imported snapshot {snapshot} with {raw_count} archived crawl files.")


if __name__ == "__main__":
    main()
