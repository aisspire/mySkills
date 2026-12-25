"""固定统计查询。只读已有统计信息，不加载扩展或执行维护命令。"""
from __future__ import annotations

from .errors import MetadataError


_DATABASE = {
    "overview": """
        SELECT datname, numbackends, xact_commit, xact_rollback,
               blks_read, blks_hit, deadlocks, stats_reset
        FROM pg_catalog.pg_stat_database WHERE datname = current_database()
    """,
    "activity": """
        SELECT pid, usename, state, wait_event_type, wait_event,
               xact_start, query_start
        FROM pg_catalog.pg_stat_activity WHERE datname = current_database()
        ORDER BY query_start NULLS LAST
    """,
    "locks": """
        SELECT l.pid, l.locktype, l.mode, l.granted,
               l.relation::regclass::text AS relation
        FROM pg_catalog.pg_locks l
        JOIN pg_catalog.pg_stat_activity a ON a.pid = l.pid
        WHERE a.datname = current_database()
        ORDER BY l.granted, l.pid
    """,
}
_TABLES = {
    "tables": """
        SELECT schemaname, relname, seq_scan, idx_scan, n_live_tup,
               n_dead_tup, last_autovacuum, last_analyze, last_autoanalyze
        FROM pg_catalog.pg_stat_user_tables
    """,
    "indexes": """
        SELECT schemaname, relname, indexrelname, idx_scan, idx_tup_read, idx_tup_fetch
        FROM pg_catalog.pg_stat_user_indexes
    """,
    "storage": """
        SELECT schemaname, relname, pg_relation_size(relid) AS table_bytes,
               pg_indexes_size(relid) AS index_bytes,
               pg_total_relation_size(relid) AS total_bytes
        FROM pg_catalog.pg_stat_user_tables
    """,
}
CATEGORIES = frozenset(_DATABASE) | frozenset(_TABLES) | {"slow_queries"}


def stats_statement(cursor, category: str, schema: str, table: str | None):
    if category in _DATABASE:
        return _DATABASE[category], None
    if category in _TABLES:
        query = _TABLES[category] + " WHERE schemaname = %s"
        params = [schema]
        if table is not None:
            query += " AND relname = %s"
            params.append(table)
        return query + " ORDER BY relname", tuple(params)
    if category != "slow_queries":
        raise MetadataError("Unknown statistics category.")
    # 只使用属于扩展的视图。不要假定扩展安装在 public 或信任搜索路径。
    cursor.execute("""
        SELECT n.nspname
        FROM pg_catalog.pg_extension e
        JOIN pg_catalog.pg_namespace n ON n.oid = e.extnamespace
        JOIN pg_catalog.pg_class c ON c.relnamespace = n.oid
        JOIN pg_catalog.pg_depend d ON d.objid = c.oid AND d.refobjid = e.oid
        WHERE e.extname = 'pg_stat_statements' AND c.relname = e.extname
          AND c.relkind = 'v' AND d.deptype = 'e'
          AND d.classid = 'pg_class'::regclass AND d.refclassid = 'pg_extension'::regclass
    """)
    extension = cursor.fetchone()
    if not extension:
        raise MetadataError("Statement statistics are unavailable.")
    from psycopg import sql

    return sql.SQL("""
        SELECT queryid, calls, mean_exec_time, total_exec_time, rows,
               shared_blks_hit, shared_blks_read, query
        FROM {}.pg_stat_statements
        WHERE dbid = (SELECT oid FROM pg_catalog.pg_database WHERE datname = current_database())
          AND calls > 0
        ORDER BY mean_exec_time DESC LIMIT 100
    """).format(sql.Identifier(extension[0])), None
