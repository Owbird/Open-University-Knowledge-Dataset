-- PostgreSQL 18
-- Open University Knowledge Dataset
-- Snapshot-scoped archival and analytical schema.
--
-- This script defines the schema only.
-- It does not import data, read files or modify existing datasets.

CREATE SCHEMA oukd;

COMMENT ON SCHEMA oukd IS
    'Open University Knowledge Dataset snapshots, extraction records and provenance.';


-- =====================================================================
-- 1. Dataset snapshots
-- =====================================================================

CREATE TABLE oukd.snapshots (
    snapshot_id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    snapshot_name       text NOT NULL UNIQUE,
    description         text,
    captured_at         timestamptz,
    registered_at       timestamptz NOT NULL DEFAULT current_timestamp,
    source_directory    text,
    pipeline_version    text,
    metadata            jsonb NOT NULL DEFAULT '{}'::jsonb,

    CONSTRAINT snapshots_name_nonempty
        CHECK (btrim(snapshot_name) <> ''),

    CONSTRAINT snapshots_metadata_object
        CHECK (jsonb_typeof(metadata) = 'object')
);

COMMENT ON TABLE oukd.snapshots IS
    'One record per dataset snapshot. All dataset records belong to a snapshot.';

COMMENT ON COLUMN oukd.snapshots.captured_at IS
    'Time the snapshot was produced, when known. Distinct from database registration time.';


-- =====================================================================
-- 3. Raw crawl files
-- =====================================================================

CREATE TABLE oukd.raw_files (
    snapshot_id         bigint NOT NULL,
    file_id             bigint NOT NULL,
    relative_path       text NOT NULL,
    domain_directory    text,
    file_kind           text NOT NULL,
    size_bytes          bigint,
    sha256              text,
    modified_at         timestamptz,
    metadata            jsonb NOT NULL DEFAULT '{}'::jsonb,

    PRIMARY KEY (snapshot_id, file_id),

    CONSTRAINT raw_files_snapshot_fk
        FOREIGN KEY (snapshot_id)
        REFERENCES oukd.snapshots (snapshot_id)
        ON DELETE CASCADE,

    CONSTRAINT raw_files_path_unique
        UNIQUE (snapshot_id, relative_path),

    CONSTRAINT raw_files_path_nonempty
        CHECK (relative_path <> ''),

    CONSTRAINT raw_files_kind_nonempty
        CHECK (file_kind <> ''),

    CONSTRAINT raw_files_size_nonnegative
        CHECK (size_bytes >= 0),

    CONSTRAINT raw_files_sha256_format
        CHECK (sha256 ~ '^[0-9A-Fa-f]{64}$'),

    CONSTRAINT raw_files_metadata_object
        CHECK (jsonb_typeof(metadata) = 'object')
);

COMMENT ON TABLE oukd.raw_files IS
    'Manifest of files under the crawl data directory, including HTML and crawl state files.';

COMMENT ON COLUMN oukd.raw_files.relative_path IS
    'Exact path relative to the snapshot data directory.';

COMMENT ON COLUMN oukd.raw_files.file_kind IS
    'File classification, for example html, crawl_state or other.';

CREATE INDEX raw_files_domain_idx
    ON oukd.raw_files (snapshot_id, domain_directory);

CREATE INDEX raw_files_kind_idx
    ON oukd.raw_files (snapshot_id, file_kind);

CREATE INDEX raw_files_sha256_idx
    ON oukd.raw_files (snapshot_id, sha256)
    WHERE sha256 IS NOT NULL;


-- Optional byte-for-byte storage.
-- A raw_files record can exist without a corresponding byte record.

CREATE TABLE oukd.raw_file_bytes (
    snapshot_id         bigint NOT NULL,
    file_id             bigint NOT NULL,
    content             bytea NOT NULL,

    PRIMARY KEY (snapshot_id, file_id),

    CONSTRAINT raw_file_bytes_file_fk
        FOREIGN KEY (snapshot_id, file_id)
        REFERENCES oukd.raw_files (snapshot_id, file_id)
        ON DELETE CASCADE
);

COMMENT ON TABLE oukd.raw_file_bytes IS
    'Original file bytes, stored separately from file metadata.';

ALTER TABLE oukd.raw_file_bytes
    ALTER COLUMN content SET STORAGE EXTENDED;


-- Optional parsed representation of .crawl_state.json.
-- The original bytes remain independently preservable.

CREATE TABLE oukd.crawl_states (
    snapshot_id         bigint NOT NULL,
    file_id             bigint NOT NULL,
    payload             jsonb NOT NULL,

    PRIMARY KEY (snapshot_id, file_id),

    CONSTRAINT crawl_states_file_fk
        FOREIGN KEY (snapshot_id, file_id)
        REFERENCES oukd.raw_files (snapshot_id, file_id)
        ON DELETE CASCADE
);

COMMENT ON TABLE oukd.crawl_states IS
    'Parsed crawl state JSON. Its internal structure is deliberately unrestricted.';


-- =====================================================================
-- 4. Inventory
-- =====================================================================

CREATE TABLE oukd.inventory (
    snapshot_id         bigint NOT NULL,
    inventory_position  bigint NOT NULL,

    institution         text NOT NULL,
    institution_domain  text NOT NULL,
    domain              text NOT NULL,
    source_url          text NOT NULL,
    url_status          text NOT NULL,
    local_path          text NOT NULL,
    file_type           text NOT NULL,
    size_bytes          text NOT NULL,
    sha256              text NOT NULL,
    duplicate_of        text NOT NULL,
    error               text NOT NULL,

    PRIMARY KEY (snapshot_id, inventory_position),

    CONSTRAINT inventory_snapshot_fk
        FOREIGN KEY (snapshot_id)
        REFERENCES oukd.snapshots (snapshot_id)
        ON DELETE CASCADE,

    CONSTRAINT inventory_position_positive
        CHECK (inventory_position >= 1)
);

COMMENT ON TABLE oukd.inventory IS
    'Original inventory.csv records. All eleven CSV fields retain their original string values.';

COMMENT ON COLUMN oukd.inventory.inventory_position IS
    'One-based logical CSV record position assigned during import, excluding the header. Independent of source inventory_row values.';

COMMENT ON COLUMN oukd.inventory.size_bytes IS
    'Original CSV string, including an empty string or an unexpected representation.';

COMMENT ON COLUMN oukd.inventory.duplicate_of IS
    'Original duplicate reference. No assumption is made about its format or target.';

CREATE INDEX inventory_institution_domain_idx
    ON oukd.inventory (snapshot_id, institution_domain);

CREATE INDEX inventory_domain_idx
    ON oukd.inventory (snapshot_id, domain);

CREATE INDEX inventory_status_idx
    ON oukd.inventory (snapshot_id, url_status);

CREATE INDEX inventory_file_type_idx
    ON oukd.inventory (snapshot_id, file_type);

CREATE INDEX inventory_sha256_idx
    ON oukd.inventory (snapshot_id, sha256)
    WHERE sha256 <> '';

CREATE INDEX inventory_duplicate_idx
    ON oukd.inventory (snapshot_id, inventory_position)
    WHERE duplicate_of <> '';

CREATE INDEX inventory_error_idx
    ON oukd.inventory (snapshot_id, inventory_position)
    WHERE error <> '';

-- Expression indexes avoid placing arbitrarily long paths and URLs
-- directly into B-tree index entries.

CREATE INDEX inventory_local_path_md5_idx
    ON oukd.inventory (snapshot_id, md5(local_path))
    WHERE local_path <> '';

CREATE INDEX inventory_source_url_md5_idx
    ON oukd.inventory (snapshot_id, md5(source_url))
    WHERE source_url <> '';


-- =====================================================================
-- 5. Verified inventory row references
-- =====================================================================

CREATE TABLE oukd.inventory_row_map (
    snapshot_id         bigint NOT NULL,
    inventory_row       bigint NOT NULL,
    inventory_position  bigint NOT NULL,
    resolution_method   text NOT NULL,
    resolution_notes    text,

    PRIMARY KEY (snapshot_id, inventory_row),

    CONSTRAINT inventory_row_map_inventory_fk
        FOREIGN KEY (snapshot_id, inventory_position)
        REFERENCES oukd.inventory (snapshot_id, inventory_position)
        ON DELETE CASCADE,

    CONSTRAINT inventory_row_map_method_nonempty
        CHECK (btrim(resolution_method) <> '')
);

COMMENT ON TABLE oukd.inventory_row_map IS
    'Verified mapping between inventory_row values emitted by the extraction pipeline and logical CSV record positions.';

COMMENT ON COLUMN oukd.inventory_row_map.inventory_row IS
    'Original pipeline row identifier. No zero-based or one-based convention is imposed.';

CREATE INDEX inventory_row_map_position_idx
    ON oukd.inventory_row_map (snapshot_id, inventory_position);


-- =====================================================================
-- 6. Verified links between inventory records and physical files
-- =====================================================================

CREATE TABLE oukd.inventory_file_links (
    snapshot_id         bigint NOT NULL,
    inventory_position  bigint NOT NULL,
    file_id             bigint NOT NULL,
    resolution_method   text NOT NULL,
    resolution_notes    text,

    PRIMARY KEY (snapshot_id, inventory_position, file_id),

    CONSTRAINT inventory_file_links_inventory_fk
        FOREIGN KEY (snapshot_id, inventory_position)
        REFERENCES oukd.inventory (snapshot_id, inventory_position)
        ON DELETE CASCADE,

    CONSTRAINT inventory_file_links_file_fk
        FOREIGN KEY (snapshot_id, file_id)
        REFERENCES oukd.raw_files (snapshot_id, file_id)
        ON DELETE CASCADE,

    CONSTRAINT inventory_file_links_method_nonempty
        CHECK (btrim(resolution_method) <> '')
);

COMMENT ON TABLE oukd.inventory_file_links IS
    'Verified associations between inventory records and files in the crawl directory.';

CREATE INDEX inventory_file_links_file_idx
    ON oukd.inventory_file_links (snapshot_id, file_id);


-- =====================================================================
-- 7. Extracted corpus documents
-- =====================================================================

CREATE TABLE oukd.documents (
    snapshot_id         bigint NOT NULL,
    document_position   bigint NOT NULL,

    document_id         text,
    institution         text,
    institution_domain  text,
    domain              text,
    source_url          text,
    url_status          text,
    local_path          text,
    title               text,
    "text"              text,
    encoding            text,
    tables              jsonb NOT NULL,
    content_selection   text,
    character_count     bigint,
    word_count          bigint,
    html_sha256         text,
    text_sha256         text,
    duplicate_text_of   text,
    sources             jsonb NOT NULL,
    flags               jsonb NOT NULL,

    extra_fields        jsonb NOT NULL DEFAULT '{}'::jsonb,

    PRIMARY KEY (snapshot_id, document_position),

    CONSTRAINT documents_snapshot_fk
        FOREIGN KEY (snapshot_id)
        REFERENCES oukd.snapshots (snapshot_id)
        ON DELETE CASCADE,

    CONSTRAINT documents_position_positive
        CHECK (document_position >= 1),

    CONSTRAINT documents_character_count_nonnegative
        CHECK (character_count >= 0),

    CONSTRAINT documents_word_count_nonnegative
        CHECK (word_count >= 0),

    CONSTRAINT documents_tables_array
        CHECK (jsonb_typeof(tables) = 'array'),

    CONSTRAINT documents_sources_array
        CHECK (jsonb_typeof(sources) = 'array'),

    CONSTRAINT documents_flags_array
        CHECK (jsonb_typeof(flags) = 'array'),

    CONSTRAINT documents_extra_fields_object
        CHECK (jsonb_typeof(extra_fields) = 'object')
);

COMMENT ON TABLE oukd.documents IS
    'Extracted documents in their original corpus.jsonl record order.';

COMMENT ON COLUMN oukd.documents.document_position IS
    'One-based JSONL record position assigned during import.';

COMMENT ON COLUMN oukd.documents.document_id IS
    'Document identifier supplied by the extraction pipeline. Uniqueness is not assumed.';

COMMENT ON COLUMN oukd.documents.sources IS
    'Complete ordered source array, including cleaning flags and original inventory_row values.';

COMMENT ON COLUMN oukd.documents.tables IS
    'Original ordered array of extracted tables.';

COMMENT ON COLUMN oukd.documents.duplicate_text_of IS
    'Original text duplicate reference, retained even if its target cannot be resolved.';

COMMENT ON COLUMN oukd.documents.extra_fields IS
    'Additional top-level JSON fields introduced by other pipeline versions.';

ALTER TABLE oukd.documents
    ALTER COLUMN "text" SET STORAGE EXTENDED,
    ALTER COLUMN tables SET STORAGE EXTENDED,
    ALTER COLUMN sources SET STORAGE EXTENDED;

CREATE INDEX documents_document_id_idx
    ON oukd.documents (snapshot_id, document_id)
    WHERE document_id IS NOT NULL AND document_id <> '';

CREATE INDEX documents_institution_domain_idx
    ON oukd.documents (snapshot_id, institution_domain);

CREATE INDEX documents_domain_idx
    ON oukd.documents (snapshot_id, domain);

CREATE INDEX documents_status_idx
    ON oukd.documents (snapshot_id, url_status);

CREATE INDEX documents_content_selection_idx
    ON oukd.documents (snapshot_id, content_selection);

CREATE INDEX documents_html_sha256_idx
    ON oukd.documents (snapshot_id, html_sha256)
    WHERE html_sha256 IS NOT NULL AND html_sha256 <> '';

CREATE INDEX documents_text_sha256_idx
    ON oukd.documents (snapshot_id, text_sha256)
    WHERE text_sha256 IS NOT NULL AND text_sha256 <> '';

CREATE INDEX documents_duplicate_text_idx
    ON oukd.documents (snapshot_id, duplicate_text_of)
    WHERE duplicate_text_of IS NOT NULL AND duplicate_text_of <> '';

CREATE INDEX documents_source_url_md5_idx
    ON oukd.documents (snapshot_id, md5(source_url))
    WHERE source_url IS NOT NULL AND source_url <> '';

CREATE INDEX documents_local_path_md5_idx
    ON oukd.documents (snapshot_id, md5(local_path))
    WHERE local_path IS NOT NULL AND local_path <> '';

CREATE INDEX documents_word_count_idx
    ON oukd.documents (snapshot_id, word_count);

CREATE INDEX documents_flags_gin_idx
    ON oukd.documents USING gin (flags jsonb_path_ops);

CREATE INDEX documents_sources_gin_idx
    ON oukd.documents USING gin (sources jsonb_path_ops);


-- =====================================================================
-- 8. Corpus audit records
-- =====================================================================

CREATE TABLE oukd.audit_records (
    snapshot_id         bigint NOT NULL,
    audit_position      bigint NOT NULL,

    decision            text,
    reason              text,
    flags               jsonb NOT NULL,
    source              jsonb NOT NULL,
    title               text,
    content_selection   text,
    evidence            jsonb NOT NULL,
    text_excerpt        text,

    extra_fields        jsonb NOT NULL DEFAULT '{}'::jsonb,

    PRIMARY KEY (snapshot_id, audit_position),

    CONSTRAINT audit_records_snapshot_fk
        FOREIGN KEY (snapshot_id)
        REFERENCES oukd.snapshots (snapshot_id)
        ON DELETE CASCADE,

    CONSTRAINT audit_records_position_positive
        CHECK (audit_position >= 1),

    CONSTRAINT audit_records_flags_array
        CHECK (jsonb_typeof(flags) = 'array'),

    CONSTRAINT audit_records_source_object
        CHECK (jsonb_typeof(source) = 'object'),

    CONSTRAINT audit_records_evidence_object
        CHECK (jsonb_typeof(evidence) = 'object'),

    CONSTRAINT audit_records_extra_fields_object
        CHECK (jsonb_typeof(extra_fields) = 'object')
);

COMMENT ON TABLE oukd.audit_records IS
    'Extraction decisions in their original corpus_audit.jsonl record order.';

COMMENT ON COLUMN oukd.audit_records.source IS
    'Complete original source object, including its inventory reference and cleaning flags.';

CREATE INDEX audit_records_decision_idx
    ON oukd.audit_records (snapshot_id, decision);

CREATE INDEX audit_records_reason_idx
    ON oukd.audit_records (snapshot_id, reason);

CREATE INDEX audit_records_content_selection_idx
    ON oukd.audit_records (snapshot_id, content_selection);

CREATE INDEX audit_records_inventory_row_idx
    ON oukd.audit_records (
        snapshot_id,
        (source ->> 'inventory_row')
    );

CREATE INDEX audit_records_domain_idx
    ON oukd.audit_records (
        snapshot_id,
        (source ->> 'domain')
    );

CREATE INDEX audit_records_flags_gin_idx
    ON oukd.audit_records USING gin (flags jsonb_path_ops);


-- =====================================================================
-- 9. Corpus errors
-- =====================================================================

CREATE TABLE oukd.corpus_errors (
    snapshot_id         bigint NOT NULL,
    error_position      bigint NOT NULL,
    payload             jsonb NOT NULL,

    PRIMARY KEY (snapshot_id, error_position),

    CONSTRAINT corpus_errors_snapshot_fk
        FOREIGN KEY (snapshot_id)
        REFERENCES oukd.snapshots (snapshot_id)
        ON DELETE CASCADE,

    CONSTRAINT corpus_errors_position_positive
        CHECK (error_position >= 1)
);

COMMENT ON TABLE oukd.corpus_errors IS
    'Original corpus_errors.jsonl records. The JSON structure is unrestricted because the inspected file was empty.';

COMMENT ON COLUMN oukd.corpus_errors.payload IS
    'Any valid PostgreSQL JSONB value, including a JSON null.';


-- =====================================================================
-- 10. Corpus summary
-- =====================================================================

CREATE TABLE oukd.corpus_summaries (
    snapshot_id         bigint PRIMARY KEY,
    payload             jsonb NOT NULL,

    CONSTRAINT corpus_summaries_snapshot_fk
        FOREIGN KEY (snapshot_id)
        REFERENCES oukd.snapshots (snapshot_id)
        ON DELETE CASCADE,

    CONSTRAINT corpus_summaries_payload_object
        CHECK (jsonb_typeof(payload) = 'object')
);

COMMENT ON TABLE oukd.corpus_summaries IS
    'Complete corpus_summary.json object as produced by the extraction pipeline.';


-- =====================================================================
-- 11. Verified duplicate relationships
-- =====================================================================

-- These tables supplement the original duplicate reference strings.
-- An unresolved reference remains available in the original record.
-- Neither file hashes nor text hashes are treated as unique identifiers.

CREATE TABLE oukd.inventory_duplicate_links (
    snapshot_id                 bigint NOT NULL,
    inventory_position          bigint NOT NULL,
    target_inventory_position   bigint NOT NULL,
    resolution_method           text NOT NULL,
    resolution_notes            text,

    PRIMARY KEY (
        snapshot_id,
        inventory_position,
        target_inventory_position
    ),

    CONSTRAINT inventory_duplicate_links_source_fk
        FOREIGN KEY (snapshot_id, inventory_position)
        REFERENCES oukd.inventory (snapshot_id, inventory_position)
        ON DELETE CASCADE,

    CONSTRAINT inventory_duplicate_links_target_fk
        FOREIGN KEY (snapshot_id, target_inventory_position)
        REFERENCES oukd.inventory (snapshot_id, inventory_position)
        ON DELETE CASCADE,

    CONSTRAINT inventory_duplicate_links_distinct
        CHECK (inventory_position <> target_inventory_position),

    CONSTRAINT inventory_duplicate_links_method_nonempty
        CHECK (btrim(resolution_method) <> '')
);

COMMENT ON TABLE oukd.inventory_duplicate_links IS
    'Resolved inventory duplicate references within a snapshot.';

CREATE INDEX inventory_duplicate_links_target_idx
    ON oukd.inventory_duplicate_links (
        snapshot_id,
        target_inventory_position
    );


CREATE TABLE oukd.document_duplicate_links (
    snapshot_id                 bigint NOT NULL,
    document_position           bigint NOT NULL,
    target_document_position    bigint NOT NULL,
    resolution_method           text NOT NULL,
    resolution_notes            text,

    PRIMARY KEY (
        snapshot_id,
        document_position,
        target_document_position
    ),

    CONSTRAINT document_duplicate_links_source_fk
        FOREIGN KEY (snapshot_id, document_position)
        REFERENCES oukd.documents (snapshot_id, document_position)
        ON DELETE CASCADE,

    CONSTRAINT document_duplicate_links_target_fk
        FOREIGN KEY (snapshot_id, target_document_position)
        REFERENCES oukd.documents (snapshot_id, document_position)
        ON DELETE CASCADE,

    CONSTRAINT document_duplicate_links_distinct
        CHECK (document_position <> target_document_position),

    CONSTRAINT document_duplicate_links_method_nonempty
        CHECK (btrim(resolution_method) <> '')
);

COMMENT ON TABLE oukd.document_duplicate_links IS
    'Resolved document text duplicate references within a snapshot.';

CREATE INDEX document_duplicate_links_target_idx
    ON oukd.document_duplicate_links (
        snapshot_id,
        target_document_position
    );


-- =====================================================================
-- 12. Safe conversion of source inventory row identifiers
-- =====================================================================

CREATE FUNCTION oukd.try_bigint(input_value text)
RETURNS bigint
LANGUAGE plpgsql
IMMUTABLE
STRICT
PARALLEL SAFE
AS $function$
BEGIN
    RETURN input_value::bigint;
EXCEPTION
    WHEN invalid_text_representation OR numeric_value_out_of_range THEN
        RETURN NULL;
END;
$function$;

COMMENT ON FUNCTION oukd.try_bigint(text) IS
    'Returns a bigint when conversion succeeds. Returns SQL NULL for invalid or out-of-range values.';


-- =====================================================================
-- 13. Inventory views
-- =====================================================================

CREATE VIEW oukd.v_inventory AS
SELECT
    i.*,

    CASE
        WHEN i.size_bytes ~ '^[0-9]+$'
        THEN oukd.try_bigint(i.size_bytes)
    END AS size_bytes_numeric,

    (i.sha256 ~ '^[0-9A-Fa-f]{64}$') AS has_valid_sha256,
    (i.duplicate_of <> '') AS has_duplicate_reference,
    (i.error <> '') AS has_error

FROM oukd.inventory AS i;

COMMENT ON VIEW oukd.v_inventory IS
    'Inventory values with derived analytical fields. Original CSV strings remain unchanged.';


-- =====================================================================
-- 14. Ordered document sources
-- =====================================================================

CREATE VIEW oukd.v_document_sources AS
SELECT
    d.snapshot_id,
    d.document_position,
    d.document_id,
    s.source_position,

    s.source_payload ->> 'institution'         AS institution,
    s.source_payload ->> 'institution_domain'  AS institution_domain,
    s.source_payload ->> 'domain'              AS domain,
    s.source_payload ->> 'source_url'          AS source_url,
    s.source_payload ->> 'url_status'          AS url_status,
    s.source_payload ->> 'local_path'          AS local_path,
    s.source_payload ->> 'file_type'           AS file_type,
    s.source_payload ->> 'size_bytes'          AS size_bytes,
    s.source_payload ->> 'sha256'              AS sha256,
    s.source_payload ->> 'duplicate_of'        AS duplicate_of,
    s.source_payload ->> 'error'               AS error,

    oukd.try_bigint(
        s.source_payload ->> 'inventory_row'
    ) AS inventory_row,

    s.source_payload ->> 'html_sha256'         AS html_sha256,
    s.source_payload -> 'cleaning_flags'       AS cleaning_flags,

    s.source_payload

FROM oukd.documents AS d

CROSS JOIN LATERAL
    jsonb_array_elements(d.sources)
    WITH ORDINALITY AS s(source_payload, source_position);

COMMENT ON VIEW oukd.v_document_sources IS
    'One row per document source, with its original one-based array position and complete source object.';


-- =====================================================================
-- 15. Audit source view
-- =====================================================================

CREATE VIEW oukd.v_audit_sources AS
SELECT
    a.snapshot_id,
    a.audit_position,
    a.decision,
    a.reason,

    a.source ->> 'institution'         AS institution,
    a.source ->> 'institution_domain'  AS institution_domain,
    a.source ->> 'domain'              AS domain,
    a.source ->> 'source_url'          AS source_url,
    a.source ->> 'url_status'          AS url_status,
    a.source ->> 'local_path'          AS local_path,
    a.source ->> 'file_type'           AS file_type,
    a.source ->> 'size_bytes'          AS size_bytes,
    a.source ->> 'sha256'              AS sha256,
    a.source ->> 'duplicate_of'        AS duplicate_of,
    a.source ->> 'error'               AS error,

    oukd.try_bigint(
        a.source ->> 'inventory_row'
    ) AS inventory_row,

    a.source ->> 'html_sha256'         AS html_sha256,
    a.source -> 'cleaning_flags'       AS cleaning_flags,

    a.source AS source_payload

FROM oukd.audit_records AS a;

COMMENT ON VIEW oukd.v_audit_sources IS
    'Audit source fields exposed for relational queries, with the original JSON object retained.';


-- =====================================================================
-- 16. Document and audit provenance
-- =====================================================================

CREATE VIEW oukd.v_document_provenance AS
SELECT
    s.snapshot_id,
    s.document_position,
    s.document_id,
    s.source_position,
    s.inventory_row,

    m.inventory_position,
    m.resolution_method AS row_resolution_method,

    s.source_url AS source_url,
    s.local_path AS source_local_path,
    s.html_sha256 AS source_html_sha256,
    s.cleaning_flags,

    i.source_url AS inventory_source_url,
    i.local_path AS inventory_local_path,
    i.sha256 AS inventory_sha256,

    l.file_id,
    l.resolution_method AS file_resolution_method,

    f.relative_path AS raw_relative_path,
    f.sha256 AS raw_sha256,

    (b.file_id IS NOT NULL) AS raw_bytes_stored,

    s.source_payload

FROM oukd.v_document_sources AS s

LEFT JOIN oukd.inventory_row_map AS m
    ON m.snapshot_id = s.snapshot_id
   AND m.inventory_row = s.inventory_row

LEFT JOIN oukd.inventory AS i
    ON i.snapshot_id = m.snapshot_id
   AND i.inventory_position = m.inventory_position

LEFT JOIN oukd.inventory_file_links AS l
    ON l.snapshot_id = i.snapshot_id
   AND l.inventory_position = i.inventory_position

LEFT JOIN oukd.raw_files AS f
    ON f.snapshot_id = l.snapshot_id
   AND f.file_id = l.file_id

LEFT JOIN oukd.raw_file_bytes AS b
    ON b.snapshot_id = f.snapshot_id
   AND b.file_id = f.file_id;

COMMENT ON VIEW oukd.v_document_provenance IS
    'Document sources and their verified inventory and raw file associations. Unresolved sources remain visible.';


CREATE VIEW oukd.v_audit_provenance AS
SELECT
    a.snapshot_id,
    a.audit_position,
    a.decision,
    a.reason,
    a.inventory_row,

    m.inventory_position,
    m.resolution_method AS row_resolution_method,

    a.source_url AS source_url,
    a.local_path AS source_local_path,
    a.html_sha256 AS source_html_sha256,
    a.cleaning_flags,

    i.source_url AS inventory_source_url,
    i.local_path AS inventory_local_path,
    i.sha256 AS inventory_sha256,

    l.file_id,
    l.resolution_method AS file_resolution_method,

    f.relative_path AS raw_relative_path,
    f.sha256 AS raw_sha256,

    (b.file_id IS NOT NULL) AS raw_bytes_stored,

    a.source_payload

FROM oukd.v_audit_sources AS a

LEFT JOIN oukd.inventory_row_map AS m
    ON m.snapshot_id = a.snapshot_id
   AND m.inventory_row = a.inventory_row

LEFT JOIN oukd.inventory AS i
    ON i.snapshot_id = m.snapshot_id
   AND i.inventory_position = m.inventory_position

LEFT JOIN oukd.inventory_file_links AS l
    ON l.snapshot_id = i.snapshot_id
   AND l.inventory_position = i.inventory_position

LEFT JOIN oukd.raw_files AS f
    ON f.snapshot_id = l.snapshot_id
   AND f.file_id = l.file_id

LEFT JOIN oukd.raw_file_bytes AS b
    ON b.snapshot_id = f.snapshot_id
   AND b.file_id = f.file_id;

COMMENT ON VIEW oukd.v_audit_provenance IS
    'Audit decisions and their verified inventory and raw file associations.';


-- =====================================================================
-- 17. Ordered extracted tables and flags
-- =====================================================================

CREATE VIEW oukd.v_document_tables AS
SELECT
    d.snapshot_id,
    d.document_position,
    d.document_id,
    t.table_position,
    t.table_payload

FROM oukd.documents AS d

CROSS JOIN LATERAL
    jsonb_array_elements(d.tables)
    WITH ORDINALITY AS t(table_payload, table_position);


CREATE VIEW oukd.v_document_flags AS
SELECT
    d.snapshot_id,
    d.document_position,
    d.document_id,
    f.flag_position,
    f.flag

FROM oukd.documents AS d

CROSS JOIN LATERAL
    jsonb_array_elements(d.flags)
    WITH ORDINALITY AS f(flag, flag_position);


CREATE VIEW oukd.v_audit_flags AS
SELECT
    a.snapshot_id,
    a.audit_position,
    f.flag_position,
    f.flag

FROM oukd.audit_records AS a

CROSS JOIN LATERAL
    jsonb_array_elements(a.flags)
    WITH ORDINALITY AS f(flag, flag_position);


CREATE VIEW oukd.v_document_cleaning_flags AS
SELECT
    s.snapshot_id,
    s.document_position,
    s.document_id,
    s.source_position,
    f.flag_position,
    f.flag

FROM oukd.v_document_sources AS s

CROSS JOIN LATERAL
    jsonb_array_elements(
        CASE
            WHEN jsonb_typeof(s.cleaning_flags) = 'array'
            THEN s.cleaning_flags
            ELSE '[]'::jsonb
        END
    )
    WITH ORDINALITY AS f(flag, flag_position);


CREATE VIEW oukd.v_audit_cleaning_flags AS
SELECT
    a.snapshot_id,
    a.audit_position,
    f.flag_position,
    f.flag

FROM oukd.v_audit_sources AS a

CROSS JOIN LATERAL
    jsonb_array_elements(
        CASE
            WHEN jsonb_typeof(a.cleaning_flags) = 'array'
            THEN a.cleaning_flags
            ELSE '[]'::jsonb
        END
    )
    WITH ORDINALITY AS f(flag, flag_position);


-- =====================================================================
-- 18. Summary view
-- =====================================================================

CREATE VIEW oukd.v_corpus_summary AS
SELECT
    snapshot_id,
    payload -> 'counts'                    AS counts,
    payload -> 'documents_by_institution'  AS documents_by_institution,
    payload -> 'inventory'                 AS inventory,
    payload -> 'data_directory'            AS data_directory,
    payload -> 'audit_log'                 AS audit_log,
    payload -> 'extraction'                AS extraction,
    payload -> 'limitations'               AS limitations,
    payload

FROM oukd.corpus_summaries;

COMMENT ON VIEW oukd.v_corpus_summary IS
    'Known summary fields alongside the complete original JSON object.';


-- =====================================================================
-- 19. Hash frequency views
-- =====================================================================

CREATE VIEW oukd.v_inventory_hash_groups AS
SELECT
    snapshot_id,
    sha256,
    count(*) AS inventory_records

FROM oukd.inventory

WHERE sha256 <> ''

GROUP BY snapshot_id, sha256

HAVING count(*) > 1;


CREATE VIEW oukd.v_document_html_hash_groups AS
SELECT
    snapshot_id,
    html_sha256,
    count(*) AS document_records

FROM oukd.documents

WHERE html_sha256 IS NOT NULL
  AND html_sha256 <> ''

GROUP BY snapshot_id, html_sha256

HAVING count(*) > 1;


CREATE VIEW oukd.v_document_text_hash_groups AS
SELECT
    snapshot_id,
    text_sha256,
    count(*) AS document_records

FROM oukd.documents

WHERE text_sha256 IS NOT NULL
  AND text_sha256 <> ''

GROUP BY snapshot_id, text_sha256

HAVING count(*) > 1;


CREATE VIEW oukd.v_raw_file_hash_groups AS
SELECT
    snapshot_id,
    sha256,
    count(*) AS file_records

FROM oukd.raw_files

WHERE sha256 IS NOT NULL

GROUP BY snapshot_id, sha256

HAVING count(*) > 1;


-- =====================================================================
-- 20. Snapshot reconciliation
-- =====================================================================

CREATE VIEW oukd.v_snapshot_counts AS
SELECT
    s.snapshot_id,
    s.snapshot_name,

    (
        SELECT count(*)
        FROM oukd.raw_files AS f
        WHERE f.snapshot_id = s.snapshot_id
    ) AS raw_file_count,

    (
        SELECT count(*)
        FROM oukd.raw_file_bytes AS b
        WHERE b.snapshot_id = s.snapshot_id
    ) AS stored_raw_file_count,

    (
        SELECT count(*)
        FROM oukd.crawl_states AS c
        WHERE c.snapshot_id = s.snapshot_id
    ) AS crawl_state_count,

    (
        SELECT count(*)
        FROM oukd.inventory AS i
        WHERE i.snapshot_id = s.snapshot_id
    ) AS inventory_count,

    (
        SELECT count(*)
        FROM oukd.documents AS d
        WHERE d.snapshot_id = s.snapshot_id
    ) AS document_count,

    (
        SELECT coalesce(sum(jsonb_array_length(d.sources)), 0)
        FROM oukd.documents AS d
        WHERE d.snapshot_id = s.snapshot_id
    ) AS document_source_count,

    (
        SELECT count(*)
        FROM oukd.audit_records AS a
        WHERE a.snapshot_id = s.snapshot_id
    ) AS audit_count,

    (
        SELECT count(*)
        FROM oukd.corpus_errors AS e
        WHERE e.snapshot_id = s.snapshot_id
    ) AS error_count,

    EXISTS (
        SELECT 1
        FROM oukd.corpus_summaries AS c
        WHERE c.snapshot_id = s.snapshot_id
    ) AS has_summary

FROM oukd.snapshots AS s;

COMMENT ON VIEW oukd.v_snapshot_counts IS
    'Counts calculated from stored records for comparison with the pipeline summary.';


-- =====================================================================
-- 21. Unresolved provenance
-- =====================================================================

CREATE VIEW oukd.v_unresolved_document_sources AS
SELECT
    s.snapshot_id,
    s.document_position,
    s.document_id,
    s.source_position,
    s.inventory_row,
    s.source_payload

FROM oukd.v_document_sources AS s

LEFT JOIN oukd.inventory_row_map AS m
    ON m.snapshot_id = s.snapshot_id
   AND m.inventory_row = s.inventory_row

WHERE m.inventory_position IS NULL;


CREATE VIEW oukd.v_unresolved_audit_sources AS
SELECT
    a.snapshot_id,
    a.audit_position,
    a.inventory_row,
    a.source_payload

FROM oukd.v_audit_sources AS a

LEFT JOIN oukd.inventory_row_map AS m
    ON m.snapshot_id = a.snapshot_id
   AND m.inventory_row = a.inventory_row

WHERE m.inventory_position IS NULL;


CREATE VIEW oukd.v_unresolved_inventory_duplicates AS
SELECT
    i.snapshot_id,
    i.inventory_position,
    i.duplicate_of,
    i.sha256

FROM oukd.inventory AS i

WHERE i.duplicate_of <> ''
  AND NOT EXISTS (
      SELECT 1
      FROM oukd.inventory_duplicate_links AS l
      WHERE l.snapshot_id = i.snapshot_id
        AND l.inventory_position = i.inventory_position
  );


CREATE VIEW oukd.v_unresolved_document_duplicates AS
SELECT
    d.snapshot_id,
    d.document_position,
    d.document_id,
    d.duplicate_text_of,
    d.text_sha256

FROM oukd.documents AS d

WHERE d.duplicate_text_of IS NOT NULL
  AND d.duplicate_text_of <> ''
  AND NOT EXISTS (
      SELECT 1
      FROM oukd.document_duplicate_links AS l
      WHERE l.snapshot_id = d.snapshot_id
        AND l.document_position = d.document_position
  );


-- =====================================================================
-- 22. Raw byte integrity checks
-- =====================================================================

CREATE VIEW oukd.v_raw_file_integrity AS
SELECT
    f.snapshot_id,
    f.file_id,
    f.relative_path,

    f.size_bytes AS expected_size_bytes,
    octet_length(b.content)::bigint AS actual_size_bytes,

    f.sha256 AS expected_sha256,
    encode(sha256(b.content), 'hex') AS actual_sha256,

    (
        f.size_bytes = octet_length(b.content)::bigint
    ) AS size_matches,

    (
        lower(f.sha256) = encode(sha256(b.content), 'hex')
    ) AS sha256_matches

FROM oukd.raw_files AS f

INNER JOIN oukd.raw_file_bytes AS b
    ON b.snapshot_id = f.snapshot_id
   AND b.file_id = f.file_id;

COMMENT ON VIEW oukd.v_raw_file_integrity IS
    'Calculates byte lengths and SHA-256 digests on demand. A full scan reads all stored raw content.';
