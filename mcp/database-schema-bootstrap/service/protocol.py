from __future__ import annotations

from dataclasses import dataclass

from .config import validate_connection_id, validate_project_id
from .errors import ConfigError, PolicyError
from .policy import validate_table_name
from .sql_policy import MAX_SQL_BYTES
from .stats import CATEGORIES


@dataclass(frozen=True)
class MetadataRequest:
    project_id: str
    project_root: str
    connection_id: str
    operation: str
    table: str | None = None
    sql: str = ""
    max_rows: int = 200
    analyze: bool = False
    buffers: bool = False
    category: str = ""


# 每个操作分别声明必填和可选字段，禁止透传连接、事务或驱动参数。
_FIELDS = {
    "list_databases": (set(), set()),
    "list_tables": (set(), set()),
    "describe_table": ({"table"}, set()),
    "query": ({"sql"}, {"max_rows"}),
    "explain": ({"sql"}, {"analyze", "buffers"}),
    "database_stats": ({"category"}, {"table"}),
}


def parse_metadata_request(payload: object) -> MetadataRequest:
    if not isinstance(payload, dict):
        raise PolicyError("Metadata request must be a JSON object.")
    operation = payload.get("operation")
    if not isinstance(operation, str) or operation not in _FIELDS:
        raise PolicyError("Unsupported operation.")
    base = {"version", "project_id", "project_root", "connection_id", "operation"}
    required, optional = _FIELDS[operation]
    expected = base | required
    if not expected <= payload.keys() <= (expected | optional):
        raise PolicyError("Invalid or unexpected fields.")
    if type(payload["version"]) is not int or payload["version"] != 2:
        raise PolicyError("Metadata protocol version is unsupported.")
    project_root = payload["project_root"]
    try:
        project_id = validate_project_id(payload["project_id"])
        connection_id = validate_connection_id(payload["connection_id"])
    except ConfigError:
        raise PolicyError("Project or connection identity is invalid.") from None
    if not isinstance(project_root, str) or not project_root:
        raise PolicyError("Project root is required.")
    if "table" in payload:
        validate_table_name(payload["table"])
    if "sql" in payload:
        sql = payload["sql"]
        if (
            not isinstance(sql, str)
            or not sql.strip()
            or len(sql.encode(errors="surrogatepass")) > MAX_SQL_BYTES
        ):
            raise PolicyError("Invalid SQL length.")
    if "category" in payload:
        category = payload["category"]
        if not isinstance(category, str) or category not in CATEGORIES:
            raise PolicyError("Unknown statistics category.")
        if "table" in payload and category not in {"tables", "indexes", "storage"}:
            raise PolicyError("This category does not accept a table.")
    if "max_rows" in payload:
        limit = payload["max_rows"]
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise PolicyError("max_rows must be between 1 and 1000.")
    if any(type(payload.get(key, False)) is not bool for key in ("analyze", "buffers")):
        raise PolicyError("Invalid EXPLAIN flags.")
    if payload.get("buffers") and not payload.get("analyze"):
        raise PolicyError("BUFFERS requires ANALYZE.")
    return MetadataRequest(
        project_id, project_root, connection_id, operation,
        **{key: payload[key] for key in payload.keys() - base},
    )
