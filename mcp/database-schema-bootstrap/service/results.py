"""按行读取查询结果，保留同名列并限制序列化后的大小。"""
from __future__ import annotations

from contextlib import closing
import json
import math

from .errors import MetadataError


# 为 HTTP 外层、连接标识及截断标志预留空间。
RESULT_BYTES = 2 * 1024 * 1024 - 1024


def _value(value):
    if isinstance(value, bytes):
        return "\\x" + value.hex()
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, (tuple, list)):
        return [_value(item) for item in value]
    if isinstance(value, dict):
        return {key: _value(item) for key, item in value.items()}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode())


def read_rows(cursor, statement, params, max_rows):
    rows = []
    columns = []
    used = 0
    truncated = False
    # psycopg stream 使用扩展查询协议，服务端也会拒绝多条语句。
    with closing(cursor.stream(statement, params)) as stream:
        for row in stream:
            if not rows:
                columns = [column.name for column in cursor.description]
                used = _size(columns)
            if len(rows) == max_rows:
                truncated = True
                break
            record = _value(row)
            used += _size(record) + 1
            if used > RESULT_BYTES:
                if not rows:
                    raise MetadataError("Row exceeds response budget.")
                truncated = True
                break
            rows.append(record)
    return {"columns": columns, "rows": rows, "truncated": truncated}


def read_plan(cursor, sql, analyze, buffers):
    options = ["FORMAT JSON"]
    if analyze:
        options.extend(["ANALYZE TRUE", "BUFFERS TRUE" if buffers else "BUFFERS FALSE"])
    statement = "EXPLAIN (" + ", ".join(options) + ") " + sql
    cursor.execute(statement, prepare=True)
    plan = _value(cursor.fetchone()[0])
    if _size(plan) > RESULT_BYTES:
        raise MetadataError("Plan exceeds response budget.")
    return {"plan": plan, "analyze": analyze, "buffers": buffers}
