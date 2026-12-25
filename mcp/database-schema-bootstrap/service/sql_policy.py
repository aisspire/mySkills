"""PostgreSQL 原始语法树白名单。只校验，执行时保留原 SQL。"""
from __future__ import annotations

from .errors import PolicyError


MAX_SQL_BYTES = 65536
_ALLOWED_NODES = frozenset("""
    SelectStmt WithClause CommonTableExpr RangeVar RangeSubselect RangeFunction
    Alias JoinExpr ResTarget ColumnRef A_Star A_Const String Integer Float Boolean
    BitString A_Expr BoolExpr NullTest BooleanTest SubLink CaseExpr CaseWhen
    CoalesceExpr MinMaxExpr SQLValueFunction TypeCast TypeName RowExpr
    A_ArrayExpr A_Indirection A_Indices SortBy WindowDef FuncCall GroupingSet
    GroupingFunc CTESearchClause CTECycleClause
""".split())

_FUNCTIONS = frozenset("""
    count sum avg min max bool_and bool_or every string_agg array_agg
    json_agg jsonb_agg json_object_agg jsonb_object_agg
    stddev stddev_pop stddev_samp variance var_pop var_samp corr covar_pop
    covar_samp percentile_cont percentile_disc mode
    row_number rank dense_rank percent_rank cume_dist ntile lead lag
    first_value last_value nth_value
    abs round floor ceil ceiling trunc mod power sqrt exp ln log sign
    char_length character_length length octet_length lower upper initcap
    trim btrim ltrim rtrim left right substr substring replace strpos position like_escape
    split_part concat concat_ws starts_with regexp_replace regexp_match
    regexp_matches regexp_split_to_array
    now transaction_timestamp statement_timestamp date_trunc date_part
    extract date_bin age timezone date to_char to_date to_timestamp make_date
    generate_series unnest cardinality array_length array_position array_to_string
    string_to_array array_remove array_append
    to_json to_jsonb json_build_object jsonb_build_object json_build_array
    jsonb_build_array json_array_length jsonb_array_length json_typeof jsonb_typeof
    json_each jsonb_each json_each_text jsonb_each_text json_array_elements
    jsonb_array_elements json_array_elements_text jsonb_array_elements_text
    json_object_keys jsonb_object_keys json_extract_path_text jsonb_extract_path_text
    pg_typeof pg_column_size pg_relation_size pg_total_relation_size
    pg_indexes_size pg_size_pretty current_database
""".split())

_TYPES = frozenset("""
    int2 int4 int8 numeric float4 float8 text varchar bpchar bytea bool
    timestamp timestamptz time timetz date interval json jsonb uuid inet
    cidr oid regclass bit varbit
""".split())

_OPERATORS = frozenset("""
    = <> < > <= >= + - * / % ^ || ~~ !~~ ~~* !~~* ~ !~ ~* !~*
    -> ->> #> #>> @> <@ ? ?| ?& && & | # << >> @? @@
""".split()) | {"BETWEEN", "NOT BETWEEN", "BETWEEN SYMMETRIC", "NOT BETWEEN SYMMETRIC"}


def _check_name(parts, allowed) -> None:
    names = tuple(part.sval for part in parts)
    if not names or names[:-1] not in ((), ("pg_catalog",)) or names[-1] not in allowed:
        raise PolicyError("Function, type or operator is outside the read-only allowlist.")


def _check_tree(root, ast) -> None:
    pending = [root]
    while pending:
        node = pending.pop()
        if node is None or isinstance(node, (int, float, str, bool)):
            continue
        if isinstance(node, tuple):
            pending.extend(node)
            continue
        if not isinstance(node, ast.Node) or type(node).__name__ not in _ALLOWED_NODES:
            raise PolicyError("Unsupported or modifying SQL construct.")
        if isinstance(node, ast.SelectStmt):
            if node.intoClause or node.lockingClause:
                raise PolicyError("SELECT INTO and row locking are forbidden.")
        elif isinstance(node, ast.FuncCall):
            _check_name(node.funcname, _FUNCTIONS)
        elif isinstance(node, ast.TypeName):
            _check_name(node.names, _TYPES)
        elif isinstance(node, ast.A_Expr) and node.name:
            _check_name(node.name, _OPERATORS)
        elif isinstance(node, ast.SubLink) and node.operName:
            _check_name(node.operName, _OPERATORS)
        elif isinstance(node, ast.SortBy) and node.useOp:
            _check_name(node.useOp, _OPERATORS)
        elif isinstance(node, ast.A_Indirection):
            # 字段选择也可能解析为以复合值为参数的函数调用。
            if not all(isinstance(item, ast.A_Indices) for item in node.indirection):
                raise PolicyError("Only array subscripts are allowed here.")
        pending.extend(getattr(node, field) for field in node)


def validate_query(sql: str) -> None:
    try:
        from pglast import ast, parse_sql
    except ImportError:
        raise PolicyError("SQL parser unavailable.") from None
    try:
        if not isinstance(sql, str) or "\x00" in sql or len(sql.encode()) > MAX_SQL_BYTES:
            raise PolicyError("Invalid SQL length or encoding.")
        statements = parse_sql(sql)
        if len(statements) != 1 or not isinstance(statements[0].stmt, ast.SelectStmt):
            raise PolicyError("Exactly one SELECT is required.")
        _check_tree(statements[0].stmt, ast)
    except PolicyError:
        raise
    except Exception:
        raise PolicyError("Invalid or unsupported PostgreSQL query.") from None
