-- RAG store for rca-service (rag_store.py / rag_indexer.py): similar past
-- incidents + team runbooks, embedded with RAG_EMBED_MODEL (embeddinggemma, 768 dims).
-- Same schema as the original hand-built database. Idempotent: install.sh
-- applies it on every run as rag_user in database "rag".
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS rag_documents (
    id           bigserial PRIMARY KEY,
    source       text NOT NULL,
    source_id    text NOT NULL,
    host_id      text,
    host_name    text,
    hostgroups   text[] NOT NULL DEFAULT '{}'::text[],
    trigger_id   text,
    trigger_name text,
    severity     integer,
    occurred_at  timestamptz,
    content      text NOT NULL,
    metadata     jsonb NOT NULL DEFAULT '{}'::jsonb,
    embedding    vector(768) NOT NULL,
    indexed_at   timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT rag_documents_source_source_id_key UNIQUE (source, source_id)
);
CREATE INDEX IF NOT EXISTS rag_documents_embedding_hnsw ON rag_documents USING hnsw (embedding vector_cosine_ops) WITH (m = 32, ef_construction = 256);
-- Default ef_search 40 gave recall@10 ~0.7 on this data (2026-12-04); install.sh sets it per database:
-- ALTER DATABASE rag_gemma SET hnsw.ef_search = 1000;
CREATE INDEX IF NOT EXISTS rag_documents_hostgroups ON rag_documents USING gin (hostgroups);
CREATE INDEX IF NOT EXISTS rag_documents_trigger ON rag_documents (trigger_id);

CREATE TABLE IF NOT EXISTS rag_index_state (
    source    text PRIMARY KEY,
    last_clock bigint NOT NULL DEFAULT 0,
    last_run  timestamptz
);
