-- ============================================================
-- TimescaleDB optimization for Zabbix history/trends tables.
--
-- Run ONCE, after Zabbix has created its schema (i.e. after zabbix-server's
-- first successful startup) -- scripts/timescaledb_setup.sh does this for
-- you via deploy.sh. Safe to re-run (every step uses if_not_exists).
--
-- What this does and why:
--  1. Converts history*/trends* from plain tables into TimescaleDB
--     "hypertables" partitioned by time (the `clock` column, which in
--     Zabbix is a unix-epoch integer, not a timestamp -- TimescaleDB
--     supports integer-based partitioning for exactly this case).
--     Without this, `timescale/timescaledb` is just a heavier postgres
--     image giving zero benefit -- inserts and time-range queries on a
--     multi-million-row plain table get slow as data grows; hypertables
--     keep each chunk small so both stay fast regardless of total size.
--  2. Enables native columnar compression on older chunks (chunks compress
--     to a fraction of their size), segmented by itemid so per-item
--     history queries on compressed data are still fast.
--  3. Adds a TimescaleDB retention policy that DROPS entire old chunks
--     instead of relying only on Zabbix's housekeeper doing row-by-row
--     DELETEs. This is the officially recommended pattern (much cheaper
--     than row deletes at scale). Zabbix housekeeping stays enabled too
--     (scripts/retention_setup.py) as a safety net -- with the retention
--     windows aligned, it will normally find nothing left to delete.
-- ============================================================

-- Belt-and-braces: the timescale/timescaledb image normally enables this
-- automatically on first DB init, but make sure explicitly in case this
-- volume was originally initialized with a different postgres image.
CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;

-- Needed once: lets TimescaleDB know how to compute "now" in the same
-- integer (unix-epoch-seconds) domain as the `clock` columns, which
-- compression/retention policies need.
DROP FUNCTION IF EXISTS zbx_ts_now();
CREATE OR REPLACE FUNCTION zbx_ts_now() RETURNS INTEGER
LANGUAGE SQL STABLE AS $$
    SELECT EXTRACT(EPOCH FROM NOW())::INTEGER
$$;

DO $$
DECLARE
    tbl TEXT;
    history_tables TEXT[] := ARRAY['history', 'history_uint', 'history_str', 'history_text', 'history_log'];
    trends_tables  TEXT[] := ARRAY['trends', 'trends_uint'];
BEGIN
    -- ── History tables: 1-day chunks, compress after 3 days ─────────────
    FOREACH tbl IN ARRAY history_tables LOOP
        RAISE NOTICE 'Processing history table: %', tbl;

        PERFORM create_hypertable(tbl, 'clock',
            chunk_time_interval => 86400,   -- 1 day, in seconds
            if_not_exists => TRUE,
            migrate_data => TRUE);

        PERFORM set_integer_now_func(tbl, 'zbx_ts_now', replace_if_exists => TRUE);

        EXECUTE format(
            'ALTER TABLE %I SET (timescaledb.compress, timescaledb.compress_segmentby = ''itemid'', timescaledb.compress_orderby = ''clock DESC'')',
            tbl);

        PERFORM add_compression_policy(tbl, 259200::BIGINT, if_not_exists => TRUE); -- 3 days

        -- Retention matches HISTORY_RETENTION_DAYS from .env (default 365,
        -- set by scripts/retention_setup.py on the Zabbix side). The
        -- wrapper script (timescaledb_setup.sh) substitutes __HISTORY_DAYS__
        -- below from .env before running this file.
        -- remove + add (not if_not_exists alone) so a changed *_RETENTION_DAYS
        -- in .env is actually applied on re-run
        PERFORM remove_retention_policy(tbl, if_exists => TRUE);
        PERFORM add_retention_policy(tbl, (__HISTORY_DAYS__ * 86400)::BIGINT);
    END LOOP;

    -- ── Trends tables: 7-day chunks, compress after 30 days ─────────────
    FOREACH tbl IN ARRAY trends_tables LOOP
        RAISE NOTICE 'Processing trends table: %', tbl;

        PERFORM create_hypertable(tbl, 'clock',
            chunk_time_interval => 604800,  -- 7 days, in seconds
            if_not_exists => TRUE,
            migrate_data => TRUE);

        PERFORM set_integer_now_func(tbl, 'zbx_ts_now', replace_if_exists => TRUE);

        EXECUTE format(
            'ALTER TABLE %I SET (timescaledb.compress, timescaledb.compress_segmentby = ''itemid'', timescaledb.compress_orderby = ''clock DESC'')',
            tbl);

        PERFORM add_compression_policy(tbl, 2592000::BIGINT, if_not_exists => TRUE); -- 30 days

        -- Matches TRENDS_RETENTION_DAYS from .env (default 365). Substituted
        -- by the wrapper script the same way as __HISTORY_DAYS__ above.
        -- remove + add (not if_not_exists alone) so a changed *_RETENTION_DAYS
        -- in .env is actually applied on re-run
        PERFORM remove_retention_policy(tbl, if_exists => TRUE);
        PERFORM add_retention_policy(tbl, (__TRENDS_DAYS__ * 86400)::BIGINT);
    END LOOP;
END $$;

-- Quick summary for the log
SELECT hypertable_name, num_dimensions, compression_enabled
FROM timescaledb_information.hypertables
WHERE hypertable_name = ANY(ARRAY['history','history_uint','history_str','history_text','history_log','trends','trends_uint']);
