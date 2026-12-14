"""Access raw crawl data and checkpoints in PostgreSQL."""

from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath

from dotenv import dotenv_values
import psycopg
from psycopg.types.json import Jsonb
from psycopg.rows import dict_row


DOCUMENT_FIELDS = (
    "document_id", "institution", "institution_domain", "domain", "source_url",
    "url_status", "local_path", "title", "text", "encoding", "tables",
    "content_selection", "character_count", "word_count", "html_sha256",
    "text_sha256", "duplicate_text_of", "sources", "flags",
)


@contextmanager
def open_snapshot(name=None, *, writable=False, lock=True):
    env_file = Path(__file__).resolve().parents[1] / ".env"
    url = os.environ.get("DATABASE_URL") or dotenv_values(env_file).get("DATABASE_URL")
    if not url:
        raise ValueError("Set DATABASE_URL in the environment or repository .env file")
    with psycopg.connect(url, autocommit=True) as conn:
        if not name:
            names = conn.execute("SELECT snapshot_name FROM oukd.snapshots LIMIT 2").fetchall()
            if len(names) != 1:
                raise ValueError("Specify --snapshot when the database has zero or multiple snapshots")
            name = names[0][0]
        if lock:
            conn.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (f"oukd:crawl:{name}",))
        if writable:
            conn.execute(
                "INSERT INTO oukd.snapshots (snapshot_name) VALUES (%s) ON CONFLICT DO NOTHING",
                (name,),
            )
        row = conn.execute(
            "SELECT snapshot_id FROM oukd.snapshots WHERE snapshot_name = %s", (name,),
        ).fetchone()
        if row is None:
            raise ValueError(f"No PostgreSQL snapshot named {name!r}")
        yield CrawlStore(conn, row[0], name, writable)


class CrawlStore:
    def __init__(self, conn, snapshot_id, name, writable):
        self.conn = conn
        self.snapshot_id = snapshot_id
        self.name = name
        self.next_id = None
        if writable:
            self.next_id = conn.execute(
                "SELECT coalesce(max(file_id), 0) + 1 FROM oukd.raw_files WHERE snapshot_id = %s",
                (snapshot_id,),
            ).fetchone()[0]

    def discovery_progress(self):
        state, = self.conn.execute(
            "SELECT metadata -> 'discovery' FROM oukd.snapshots WHERE snapshot_id = %s",
            (self.snapshot_id,),
        ).fetchone()
        state = state or {}
        return set(state.get("done", [])), set(state.get("urls", []))

    def save_discovery(self, done, urls):
        self.conn.execute(
            """UPDATE oukd.snapshots SET metadata = jsonb_set(metadata, '{discovery}', %s)
               WHERE snapshot_id = %s""",
            (Jsonb({"done": sorted(done), "urls": sorted(urls)}), self.snapshot_id),
        )

    def checkpoints(self):
        return self.conn.execute(
            """SELECT f.domain_directory, s.payload
               FROM oukd.raw_files f JOIN oukd.crawl_states s USING (snapshot_id, file_id)
               WHERE f.snapshot_id = %s ORDER BY f.relative_path""",
            (self.snapshot_id,),
        )

    def seeds(self):
        _, discovered = self.discovery_progress()
        if discovered:
            return sorted(discovered)
        return sorted({state["seed"] for _, state in self.checkpoints()
                       if isinstance(state, dict) and isinstance(state.get("seed"), str)})

    def is_active(self):
        key = f"oukd:crawl:{self.name}"
        acquired, = self.conn.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (key,),
        ).fetchone()
        if acquired:
            self.conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (key,))
        return not acquired

    def read(self, path):
        row = self.conn.execute(
            """SELECT b.content FROM oukd.raw_files AS f JOIN oukd.raw_file_bytes AS b
                 USING (snapshot_id, file_id)
               WHERE f.snapshot_id = %s AND f.relative_path = %s""",
            (self.snapshot_id, path),
        ).fetchone()
        return row[0] if row else None

    def exists(self, path):
        return self.conn.execute(
            """SELECT EXISTS (
                   SELECT 1 FROM oukd.raw_files AS f JOIN oukd.raw_file_bytes AS b
                     USING (snapshot_id, file_id)
                   WHERE f.snapshot_id = %s AND f.relative_path = %s)""",
            (self.snapshot_id, path),
        ).fetchone()[0]

    def has_pages(self, host):
        return self.conn.execute(
            """SELECT EXISTS (
                   SELECT 1 FROM oukd.raw_files WHERE snapshot_id = %s
                     AND domain_directory = %s AND file_kind = 'html')""",
            (self.snapshot_id, host),
        ).fetchone()[0]

    def load_state(self, host):
        row = self.conn.execute(
            """SELECT s.payload FROM oukd.raw_files AS f JOIN oukd.crawl_states AS s
                 USING (snapshot_id, file_id)
               WHERE f.snapshot_id = %s AND f.relative_path = %s""",
            (self.snapshot_id, f"{host}/.crawl_state.json"),
        ).fetchone()
        return row[0] if row and isinstance(row[0], dict) else None

    def save_state(self, host, state):
        content = json.dumps(state, ensure_ascii=False).encode("utf-8")
        self.save(f"{host}/.crawl_state.json", content, "crawl_state", state)

    def save(self, path, content, kind="html", state=None):
        if self.next_id is None:
            raise RuntimeError("The snapshot was opened for reading")
        host = PurePosixPath(path).parts[0]
        with self.conn.transaction():
            file_id, = self.conn.execute(
                """INSERT INTO oukd.raw_files
                       (snapshot_id, file_id, relative_path, domain_directory, file_kind,
                        size_bytes, sha256, modified_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, now())
                   ON CONFLICT (snapshot_id, relative_path) DO UPDATE SET
                       file_kind = excluded.file_kind, size_bytes = excluded.size_bytes,
                       sha256 = excluded.sha256, modified_at = excluded.modified_at
                   RETURNING file_id""",
                (self.snapshot_id, self.next_id, path, host, kind,
                 len(content), sha256(content).hexdigest()),
            ).fetchone()
            self.conn.execute(
                """INSERT INTO oukd.raw_file_bytes VALUES (%s, %s, %s)
                   ON CONFLICT (snapshot_id, file_id) DO UPDATE SET content = excluded.content""",
                (self.snapshot_id, file_id, content),
            )
            if state is not None:
                self.conn.execute(
                    """INSERT INTO oukd.crawl_states VALUES (%s, %s, %s)
                       ON CONFLICT (snapshot_id, file_id) DO UPDATE SET payload = excluded.payload""",
                    (self.snapshot_id, file_id, Jsonb(state)),
                )
        if file_id == self.next_id:
            self.next_id += 1

    def inventory_files(self):
        with self.conn.transaction(), self.conn.cursor("crawl_inventory") as cursor:
            cursor.execute(
                """SELECT f.relative_path, f.size_bytes, f.sha256
                   FROM oukd.raw_files AS f JOIN oukd.raw_file_bytes AS b USING (snapshot_id, file_id)
                   WHERE f.snapshot_id = %s
                   ORDER BY string_to_array(regexp_replace(f.relative_path, '(^|/)[^/]+$', ''), '/')
                                COLLATE "C",
                            f.relative_path COLLATE "C" """,
                (self.snapshot_id,),
            )
            yield from cursor

    @contextmanager
    def rebuild_inventory(self, fields):
        with self.conn.transaction():
            self.clear_corpus()
            self.conn.execute("DELETE FROM oukd.inventory WHERE snapshot_id = %s", (self.snapshot_id,))
            with self.record_writer("inventory", "inventory_position", fields) as save:
                yield save
            self.conn.execute(
                """INSERT INTO oukd.inventory_row_map
                       (snapshot_id, inventory_row, inventory_position, resolution_method)
                   SELECT snapshot_id, inventory_position + 1, inventory_position, 'Catalogue CSV order'
                   FROM oukd.inventory WHERE snapshot_id = %s""",
                (self.snapshot_id,),
            )
            self.conn.execute(
                """INSERT INTO oukd.inventory_file_links
                       (snapshot_id, inventory_position, file_id, resolution_method)
                   SELECT i.snapshot_id, i.inventory_position, f.file_id, 'Path and SHA-256'
                   FROM oukd.inventory i JOIN oukd.raw_files f
                     ON f.snapshot_id = i.snapshot_id AND i.local_path = 'data/' || f.relative_path
                    AND i.sha256 = f.sha256
                   WHERE i.snapshot_id = %s""",
                (self.snapshot_id,),
            )
            self.conn.execute(
                """INSERT INTO oukd.inventory_duplicate_links
                       (snapshot_id, inventory_position, target_inventory_position, resolution_method)
                   SELECT i.snapshot_id, i.inventory_position, d.inventory_position, 'Path and SHA-256'
                   FROM oukd.inventory i JOIN oukd.inventory d
                     ON d.snapshot_id = i.snapshot_id AND d.local_path = i.duplicate_of AND d.sha256 = i.sha256
                   WHERE i.snapshot_id = %s AND i.duplicate_of <> ''
                     AND i.inventory_position <> d.inventory_position""",
                (self.snapshot_id,),
            )

    @contextmanager
    def inventory_rows(self):
        with self.conn.transaction():
            total, = self.conn.execute(
                "SELECT count(*) FROM oukd.inventory WHERE snapshot_id = %s", (self.snapshot_id,),
            ).fetchone()
            if not total:
                raise ValueError("Run build_catalogue.py with this snapshot before building the corpus")
            with self.conn.cursor("corpus_inventory", row_factory=dict_row) as cursor:
                cursor.execute(
                    """SELECT institution, institution_domain, domain, source_url, url_status, local_path,
                              file_type, size_bytes, sha256, duplicate_of, error
                       FROM oukd.inventory WHERE snapshot_id = %s ORDER BY inventory_position""",
                    (self.snapshot_id,),
                )
                yield total, cursor

    def clear_corpus(self):
        for table in ("documents", "audit_records", "corpus_errors", "corpus_summaries"):
            self.conn.execute(f"DELETE FROM oukd.{table} WHERE snapshot_id = %s", (self.snapshot_id,))

    def copy_rows(self, table, columns, rows):
        with self.conn.cursor().copy(f"COPY oukd.{table} ({', '.join(columns)}) FROM STDIN") as copy:
            for row in rows:
                copy.write_row(row)

    @contextmanager
    def record_writer(self, table, position, fields, json_fields=()):
        columns = ("snapshot_id", position, *fields)
        buffer = []
        number = 0

        def write(record):
            nonlocal number
            number += 1
            buffer.append((self.snapshot_id, number, *(
                Jsonb(record[key]) if key in json_fields else record.get(key)
                for key in fields
            )))
            if len(buffer) >= 500:
                self.copy_rows(table, columns, buffer)
                buffer.clear()

        yield write
        if buffer:
            self.copy_rows(table, columns, buffer)

    @contextmanager
    def rebuild_corpus(self):
        audit_fields = ("decision", "reason", "flags", "source", "title", "content_selection",
                        "evidence", "text_excerpt")
        with self.conn.transaction():
            self.clear_corpus()
            with (
                self.record_writer("documents", "document_position", DOCUMENT_FIELDS,
                                   {"tables", "sources", "flags"}) as save_document,
                self.record_writer("audit_records", "audit_position", audit_fields,
                                   {"flags", "source", "evidence"}) as save_audit,
                self.record_writer("corpus_errors", "error_position", ("payload",),
                                   {"payload"}) as save_error,
            ):
                yield save_document, save_audit, save_error

    @contextmanager
    def document_rows(self):
        with self.conn.transaction(), self.conn.cursor("release_documents", row_factory=dict_row) as cursor:
            cursor.execute(
                f"""SELECT {', '.join(DOCUMENT_FIELDS)}
                    FROM oukd.documents WHERE snapshot_id = %s ORDER BY document_position""",
                (self.snapshot_id,),
            )
            yield cursor

    def save_summary(self, summary):
        self.conn.execute(
            "INSERT INTO oukd.corpus_summaries VALUES (%s, %s)", (self.snapshot_id, Jsonb(summary)),
        )
