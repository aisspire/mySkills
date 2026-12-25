from __future__ import annotations

import contextlib
import hashlib
import http.client
import importlib.util
import io
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
import uuid
from unittest import mock


ROOT = pathlib.Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / ".agents" / "skills" / "database-schema-bootstrap"
SERVICE_ROOT = ROOT / "mcp" / "database-schema-bootstrap"
CONTROL_ROOT = ROOT / "tools" / "database-schema-bootstrap"
for import_root in (CONTROL_ROOT, SERVICE_ROOT, SKILL_ROOT):
    if str(import_root) not in sys.path:
        sys.path.insert(0, str(import_root))

try:  # The repository's top-level `mcp/` is a namespace when SDK is absent.
    from mcp import Client  # type: ignore[attr-defined]  # noqa: E402
except ImportError:
    Client = None  # type: ignore[assignment,misc]
import control as control_module  # noqa: E402
from control import (  # noqa: E402
    EXCLUDE_END,
    EXCLUDE_START,
    Control,
    ControlError,
    FileLock,
    add_exclude_marker,
    remove_exclude_marker,
)
from install import Installer, _unrelated_linux_process  # noqa: E402
from installer_common import (  # noqa: E402
    InstallError,
    inspect_managed_config,
    managed_config_block,
    remove_managed_config,
    replace_managed_config,
    venv_python,
)
from mcp_server import create_server  # noqa: E402
from project_routing import ProjectMetadataRouter, ProjectRoutingError  # noqa: E402
from rpc_client import MetadataServiceClient, MetadataServiceError  # noqa: E402
import server as service_entry  # noqa: E402
from service.config import (  # noqa: E402
    ACCESS_RELATIVE_PATH,
    AccessConfig,
    PostgresProfile,
    ProjectGrant,
    access_document,
    assert_secure_config_permissions,
    atomic_write_json,
    connection_to_json,
    ensure_config_layout,
    load_access,
    load_connections,
    load_projects,
    load_secrets,
    project_document,
)
from service.errors import (  # noqa: E402
    ConfigError,
    ConnectionUnavailableError,
    MetadataError,
    PolicyError,
)
from service.gateway import MetadataGateway, UNAVAILABLE_MESSAGE  # noqa: E402
from service.http_server import MAX_REQUEST_BYTES, MetadataHttpServer  # noqa: E402
from service.postgres_metadata import PostgresMetadataService  # noqa: E402
from service.protocol import parse_metadata_request  # noqa: E402
from service.sql_policy import validate_query  # noqa: E402
from service.runtime_state import (  # noqa: E402
    remove_ready_state_if_owned,
    write_ready_state,
)
from uninstall import (  # noqa: E402
    ALL_CATEGORIES,
    DEFAULT_CATEGORIES,
    UninstallError,
    Uninstaller,
)
from tests.database_schema_bootstrap_fake_service import FakeGatewayServer  # noqa: E402


def profile(connection_id: str = "erp-ro", **overrides: object) -> PostgresProfile:
    values: dict[str, object] = {
        "connection_id": connection_id,
        "host": f"{connection_id}.example.test",
        "port": 5432,
        "database": "app",
        "connection_database": "postgres",
        "schema": "public",
        "user": "metadata_reader",
    }
    values.update(overrides)
    return PostgresProfile(**values)  # type: ignore[arg-type]


def write_central_config(
    config_root: pathlib.Path,
    *,
    profiles: dict[str, PostgresProfile] | None = None,
    passwords: dict[str, str] | None = None,
    projects: dict[str, ProjectGrant] | None = None,
) -> None:
    ensure_config_layout(config_root)
    profiles = profiles or {}
    passwords = passwords or {}
    projects = projects or {}
    atomic_write_json(
        config_root / "connections.json",
        {
            "version": 2,
            "connections": {
                connection_id: connection_to_json(value)
                for connection_id, value in profiles.items()
            },
        },
    )
    atomic_write_json(
        config_root / "secrets.json",
        {
            "version": 2,
            "secrets": {
                connection_id: {"password": value}
                for connection_id, value in passwords.items()
            },
        },
        secret=True,
    )
    atomic_write_json(
        config_root / "projects.json",
        {
            "version": 2,
            "projects": {
                project_id: project_document(value)
                for project_id, value in projects.items()
            },
        },
    )


def make_git_project(parent: pathlib.Path, name: str = "project") -> pathlib.Path:
    root = parent / name
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def with_codex_hook_state(block: str, *config_paths: str) -> tuple[str, str]:
    records = ["[hooks.state]"]
    for index, config_path in enumerate(config_paths):
        records.extend(
            [
                "",
                f'[hooks.state."{config_path}:session_start:0:0"]',
                f'trusted_hash = "sha256:{str(index + 1) * 64}"',
            ]
        )
        if index == 0:
            records.append("enabled = true")
    state = "\n".join(records)
    end_marker = "\n# <<< database-schema-bootstrap v2 managed id="
    return block.replace(end_marker, "\n\n" + state + end_marker, 1), state


class FakeTransaction:
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False


class FakeCursor:
    def __init__(self, responses: list[list[tuple[object, ...]]]):
        self.responses = list(responses)
        self.calls: list[tuple[str, object | None]] = []

    def execute(self, query: str, params: object | None = None) -> None:
        self.calls.append((query, params))

    def fetchone(self):
        return ("on",)

    def fetchall(self):
        return self.responses.pop(0)


class FakeConnection:
    def __init__(self, responses: list[list[tuple[object, ...]]]):
        self.cursor_instance = FakeCursor(responses)
        self.closed = False

    def transaction(self, *, force_rollback):
        self.force_rollback = force_rollback
        return FakeTransaction()

    def cursor(self):
        return self.cursor_instance

    def close(self):
        self.closed = True


class ConfigTests(unittest.TestCase):
    def test_strict_v2_config_loads_and_unknown_fields_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = pathlib.Path(temporary) / "config"
            write_central_config(
                config,
                profiles={"erp-ro": profile()},
                passwords={"erp-ro": "secret-value"},
            )
            self.assertEqual(load_connections(config / "connections.json")["erp-ro"].host, "erp-ro.example.test")
            self.assertEqual(load_secrets(config / "secrets.json")["erp-ro"], "secret-value")

            data = json.loads((config / "connections.json").read_text(encoding="utf-8"))
            data["connections"]["erp-ro"]["target_tables"] = ["users"]
            atomic_write_json(config / "connections.json", data)
            with self.assertRaises(ConfigError):
                load_connections(config / "connections.json")

    def test_password_is_allowed_only_in_strict_secrets_document(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = pathlib.Path(temporary) / "config"
            write_central_config(config, profiles={"erp-ro": profile()})
            data = json.loads((config / "connections.json").read_text(encoding="utf-8"))
            data["connections"]["erp-ro"]["password"] = "secret-value"
            atomic_write_json(config / "connections.json", data)
            with self.assertRaises(ConfigError) as raised:
                load_connections(config / "connections.json")
            self.assertNotIn("secret-value", str(raised.exception))

    def test_access_active_must_be_enabled_and_unknown_fields_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = pathlib.Path(temporary) / "access.json"
            project_id = str(uuid.uuid4())
            atomic_write_json(
                path,
                {
                    "version": 2,
                    "project_id": project_id,
                    "connections": {"erp-ro": {"enabled": False}},
                    "active": "erp-ro",
                },
            )
            with self.assertRaises(ConfigError):
                load_access(path)
            atomic_write_json(
                path,
                {
                    "version": 2,
                    "project_id": project_id,
                    "connections": {},
                    "active": None,
                    "extra": True,
                },
            )
            with self.assertRaises(ConfigError):
                load_access(path)

    @unittest.skipIf(os.name == "nt", "POSIX permission gate")
    def test_posix_config_and_secret_permissions_fail_closed(self):
        with tempfile.TemporaryDirectory() as temporary:
            config = pathlib.Path(temporary) / "config"
            ensure_config_layout(config)
            self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((config / "secrets.json").stat().st_mode), 0o600)
            os.chmod(config / "secrets.json", 0o644)
            with self.assertRaises(ConfigError):
                assert_secure_config_permissions(config)

    def test_atomic_json_replacement_leaves_no_temporary_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = pathlib.Path(temporary) / "config.json"
            atomic_write_json(path, {"version": 2, "value": "first"})
            atomic_write_json(path, {"version": 2, "value": "second"})
            self.assertEqual(json.loads(path.read_text())["value"], "second")
            self.assertEqual(list(path.parent.glob(".*.tmp")), [])


class PostgresAndProtocolTests(unittest.TestCase):
    def test_password_enters_only_connect_factory_and_not_result(self):
        connection = FakeConnection([[('app',)]])
        captured: dict[str, object] = {}

        def connect_factory(**kwargs: object):
            captured.update(kwargs)
            return connection

        result = PostgresMetadataService(
            profile(), "secret-value", connect_factory=connect_factory
        ).list_databases()
        self.assertEqual(result, [{"database": "app"}])
        self.assertEqual(captured["password"], "secret-value")
        self.assertNotIn("secret-value", json.dumps(result))
        self.assertIn("SET TRANSACTION READ ONLY", connection.cursor_instance.calls[0][0])
        self.assertTrue(connection.force_rollback)
        self.assertTrue(connection.closed)

    def test_fixed_table_queries_are_parameterized_and_table_injection_is_rejected(self):
        connection = FakeConnection([[('public', 'users')]])
        service = PostgresMetadataService(
            profile(), "secret-value", connect_factory=lambda **_: connection
        )
        self.assertEqual(service.list_tables()[0]["table"], "users")
        query, params = connection.cursor_instance.calls[2]
        self.assertIn("information_schema.tables", query)
        self.assertEqual(params, ("public",))
        with self.assertRaises(PolicyError):
            service.describe_table("users; SELECT 1")

    def test_protocol_accepts_only_registered_operations_and_rejects_sql_or_extra_fields(self):
        base = {
            "version": 2,
            "project_id": "33333333-3333-4333-8333-333333333333",
            "project_root": "/project",
            "connection_id": "erp-ro",
        }
        self.assertEqual(
            parse_metadata_request({**base, "operation": "list_tables"}).operation,
            "list_tables",
        )
        for payload in (
            {**base, "operation": "execute_sql", "sql": "SELECT 1"},
            {**base, "operation": "list_tables", "dsn": "postgres://secret"},
            {**base, "operation": "describe_table", "table": "users", "path": "/tmp/x"},
        ):
            with self.assertRaises(PolicyError):
                parse_metadata_request(payload)


HAS_PGLAST = importlib.util.find_spec("pglast") is not None


class ReadOnlyTests(unittest.TestCase):
    @staticmethod
    def payload(**kwargs):
        return dict(
            version=2, project_id="33333333-3333-4333-8333-333333333333",
            project_root="/test", connection_id="erp-ro", **kwargs,
        )

    def test_operation_specific_fields_types_and_bounds(self):
        def request(**fields):
            return parse_metadata_request(self.payload(**fields))

        self.assertEqual(request(operation="query", sql="SELECT 1").max_rows, 200)
        self.assertFalse(request(operation="explain", sql="SELECT 1").analyze)
        for limit in [0, 1001, True, 2.5, None, "10"]:
            with self.assertRaises(PolicyError):
                request(operation="query", sql="SELECT 1", max_rows=limit)
        for fields in (
            dict(operation="query"), dict(operation="query", sql=None),
            dict(operation="query", sql="查询" * 12000),
            dict(operation="query", sql="SELECT 1", read_only=False),
            dict(operation="explain", sql="SELECT 1", analyze=1),
            dict(operation="explain", sql="SELECT 1", buffers=True),
            dict(operation="explain", sql="SELECT 1", options="ANALYZE"),
            dict(operation="database_stats", category="reset"),
            dict(operation="database_stats", category="activity", table="a"),
            dict(operation="database_stats", category="indexes", table="a.b"),
            dict(operation="list_tables", sql="SELECT 1"),
        ):
            with self.subTest(fields=fields.keys()), self.assertRaises(PolicyError):
                request(**fields)

    def test_missing_parser_and_failed_readonly_check_never_run_query(self):
        factory = mock.Mock()
        service = PostgresMetadataService(profile(), "fixture", connect_factory=factory)
        with mock.patch.dict(sys.modules, {"pglast": None}), self.assertRaises(PolicyError):
            service.query("SELECT 1", 1)
        factory.assert_not_called()
        for value in [("off",), None]:
            conn = FakeConnection([])
            factory.return_value = conn
            cursor = conn.cursor()
            cursor.fetchone = mock.Mock(return_value=value)
            with self.assertRaises(MetadataError):
                service.list_tables()
            self.assertTrue(conn.closed and conn.force_rollback)
            self.assertEqual(len(cursor.calls), 2)
            self.assertIn("transaction_read_only", cursor.calls[1][0])

    @unittest.skipUnless(HAS_PGLAST, "Requires pglast")
    def test_readonly_ast_supports_real_analytics(self):
        for sql in (
            "SELECT * FROM public.users",
            "SELECT 'hello' LIKE 'he%' ESCAPE '#'",
            "SELECT 'DELETE; SET' AS text /* UPDATE */;",
            "SELECT u.id, sum(o.amount) FROM public.users u LEFT JOIN public.orders o "
            "ON u.id=o.uid WHERE u.id BETWEEN 1 AND 20 GROUP BY u.id HAVING count(*)>0",
            "WITH RECURSIVE t(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM t WHERE n<10) "
            "SELECT n, row_number() OVER (ORDER BY n) FROM t",
            "SELECT payload->>'a', count(*) FILTER (WHERE x IS NOT NULL) "
            "FROM app.events GROUP BY 1 ORDER BY 2 DESC LIMIT 20",
            "SELECT pg_catalog.date_trunc('day', now()), 1::int, current_date",
            "SELECT * FROM generate_series(1, 5) s WHERE s = ANY(ARRAY[1,2])",
            "SELECT x FROM public.t WHERE EXISTS (SELECT 1 FROM public.a)",
        ):
            with self.subTest(sql=sql):
                validate_query(sql)

    @unittest.skipUnless(HAS_PGLAST, "Requires pglast")
    def test_query_and_plan_deny_unsafe_nodes_before_connect(self):
        factory = mock.Mock()
        service = PostgresMetadataService(profile(), "fixture", connect_factory=factory)
        for sql in (
            "SELECT 1; SELECT 2", "SELECT 1\x00", "COMMIT", "SET ROLE foo",
            "UPDATE t SET x=1", "SELECT 1 INTO t", "SELECT * FROM t FOR UPDATE",
            "WITH t AS (DELETE FROM foo RETURNING *) SELECT * FROM t",
            "SELECT * FROM (SELECT * FROM t FOR SHARE) x",
            "SELECT 1 UNION SELECT pg_sleep(1)", "SELECT pg_catalog.set_config('a','b',false)",
            "SELECT pg_advisory_lock(1)", "SELECT pg_cancel_backend(1)",
            "SELECT pg_notify('a','b')", "SELECT nextval('x')", "SELECT app.count(*) FROM t",
            "SELECT count(*) FILTER (WHERE custom_fn()) FROM t",
            "SELECT * FROM t ORDER BY x USING OPERATOR(app.<)",
            "SELECT 1 OPERATOR(app.+) 2", "SELECT 'x'::app.text", "SELECT 1::customtype",
            "SELECT * FROM t TABLESAMPLE SYSTEM (10)", "COPY t TO STDOUT",
            "EXPLAIN ANALYZE SELECT 1", "ANALYZE t", "VACUUM", "DO 'x'", "SELECT (",
        ):
            with self.subTest(sql=sql):
                with self.assertRaises(PolicyError):
                    service.query(sql, 1)
                with self.assertRaises(PolicyError):
                    service.explain(sql, True, True)
        factory.assert_not_called()

    def connection(self):
        conn = FakeConnection([])
        cursor = conn.cursor()
        cursor.execute = mock.Mock()
        cursor.description = [mock.Mock(), mock.Mock()]
        for col in cursor.description:
            col.name = "value"
        cursor.stream = mock.Mock(return_value=(row for row in [(1, b"x"), (2, None)]))
        return conn

    @unittest.skipUnless(HAS_PGLAST, "Requires pglast")
    def test_stream_limits_and_original_sql(self):
        conn = self.connection()
        factory = mock.Mock(return_value=conn)
        service = PostgresMetadataService(profile(), "fixture", connect_factory=factory)
        sql = "SELECT * FROM public.t WHERE id % 2 = 0"
        result = service.query(sql, 1)
        self.assertEqual(result, dict(columns=["value", "value"], rows=[[1, "\\x78"]], truncated=True))
        conn.cursor().stream.assert_called_once_with(sql, None)
        self.assertTrue(conn.closed and conn.force_rollback)
        options = factory.call_args.kwargs["options"]
        self.assertIn("search_path=pg_catalog", options)
        self.assertIn("default_transaction_read_only=on", options)
        self.assertIn("standard_conforming_strings=on", options)
        self.assertEqual(conn.cursor().execute.call_args_list, [
            mock.call("SET TRANSACTION READ ONLY"),
            mock.call("SELECT pg_catalog.current_setting('transaction_read_only')"),
        ])

    def test_response_budget_and_unusual_types(self):
        from decimal import Decimal
        from service.results import read_rows
        cursor = self.connection().cursor()
        cursor.stream = lambda *_: iter_rows()
        def iter_rows():
            yield Decimal("1.230"), float("nan")
            yield "中文" * 80, None
        with mock.patch("service.results.RESULT_BYTES", 100):
            result = read_rows(cursor, "SELECT 1", None, 5)
            self.assertEqual(result["rows"], [["1.230", "nan"]])
            self.assertTrue(result["truncated"])
        with mock.patch("service.results.RESULT_BYTES", 10), self.assertRaises(MetadataError):
            read_rows(cursor, "SELECT 1", None, 5)

    @unittest.skipUnless(HAS_PGLAST, "Requires pglast")
    def test_explain_options_built_by_service(self):
        for analyze in [False, True]:
            conn = self.connection()
            conn.cursor().fetchone = mock.Mock(side_effect=[("on",), ([{"Plan": {}}],)])
            service = PostgresMetadataService(profile(), "fixture", connect_factory=lambda **_: conn)
            result = service.explain("SELECT 1", analyze, analyze)
            self.assertEqual(result["plan"], [{"Plan": {}}])
            options = "FORMAT JSON" + (", ANALYZE TRUE, BUFFERS TRUE" if analyze else "")
            conn.cursor().execute.assert_called_with(f"EXPLAIN ({options}) SELECT 1", prepare=True)
            self.assertEqual(any("15000" in c.args[0] for c in conn.cursor().execute.call_args_list), analyze)
            self.assertTrue(conn.closed and conn.force_rollback)

    @unittest.skipUnless(
        HAS_PGLAST and importlib.util.find_spec("psycopg"), "Requires pglast and psycopg"
    )
    def test_stats_sql_parses_and_extension_schema_is_quoted(self):
        from pglast import parse_sql
        from service.stats import CATEGORIES, stats_statement

        cursor = mock.Mock()
        cursor.fetchone.return_value = ('Stats "schema"',)
        for category in CATEGORIES:
            with self.subTest(category=category):
                query, params = stats_statement(cursor, category, "public", None)
                if category == "slow_queries":
                    query = query.as_string()
                    self.assertIn('"Stats ""schema""".pg_stat_statements', query)
                    self.assertIn("mean_exec_time DESC", query)
                if params:
                    query = query.replace("%s", "$1")
                self.assertEqual(len(parse_sql(query)), 1)
        self.assertEqual(len(parse_sql(cursor.execute.call_args.args[0])), 1)

    def test_stats_parameterize_table_and_do_not_install_missing_extension(self):
        for category in ["overview", "activity", "locks", "tables", "indexes", "storage", "slow_queries"]:
            conn = self.connection()
            service = PostgresMetadataService(profile(), "fixture", connect_factory=lambda **_: conn)
            if category == "slow_queries":
                conn.cursor().fetchone = mock.Mock(side_effect=[("on",), None])
                with self.assertRaises(MetadataError):
                    service.database_stats(category, None)
                conn.cursor().stream.assert_not_called()
            else:
                table = "orders" if category in ("tables", "indexes", "storage") else None
                result = service.database_stats(category, table)
                query, params = conn.cursor().stream.call_args.args
                self.assertNotIn("orders", query)
                self.assertEqual(params, ("public", table) if table else None)
                self.assertEqual(result["category"], category)
            self.assertTrue(conn.closed and conn.force_rollback)


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = pathlib.Path(self.temporary.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.project_root = os.path.normcase(os.path.abspath(self.project))
        self.access_path = self.project / ACCESS_RELATIVE_PATH
        self.access_path.parent.mkdir(parents=True)
        self.project_id = "11111111-1111-4111-8111-111111111111"
        atomic_write_json(
            self.access_path,
            access_document(
                AccessConfig(
                    self.project_id,
                    {"erp-ro": True, "reporting-ro": False},
                    "erp-ro",
                )
            ),
        )
        grant = ProjectGrant(
            self.project_id,
            self.project_root,
            ("erp-ro",),
            os.path.normcase(os.path.abspath(self.access_path)),
        )
        self.config = self.root / "config"
        write_central_config(
            self.config,
            profiles={
                "erp-ro": profile("erp-ro"),
                "reporting-ro": profile("reporting-ro"),
            },
            passwords={"erp-ro": "erp-secret", "reporting-ro": "report-secret"},
            projects={self.project_id: grant},
        )
        self.created: list[tuple[str, str]] = []

        created = self.created

        class FakeMetadata:
            def __init__(inner, selected, password, *, connect_factory=None):
                created.append((selected.connection_id, password))
                inner.selected = selected

            def list_databases(inner):
                return [{"database": inner.selected.database}]

            def list_tables(inner):
                return [{"schema": inner.selected.schema, "table": inner.selected.connection_id}]

            def describe_table(inner, table):
                return {"schema": inner.selected.schema, "table": table}

        self.gateway = MetadataGateway(self.config, service_factory=FakeMetadata)

    def payload(self, connection_id: str = "erp-ro", operation: str = "list_tables"):
        return {
            "version": 2,
            "project_id": self.project_id,
            "project_root": self.project_root,
            "connection_id": connection_id,
            "operation": operation,
        }

    def test_grant_enabled_root_and_secret_intersection_routes_connection(self):
        result = self.gateway.execute(self.payload())
        self.assertEqual(
            result,
            [{"connection_id": "erp-ro", "schema": "public", "table": "erp-ro"}],
        )
        self.assertEqual(self.created, [("erp-ro", "erp-secret")])

    def test_describe_result_includes_connection_id(self):
        payload = self.payload(operation="describe_table")
        payload["table"] = "users"
        result = self.gateway.execute(payload)
        self.assertEqual(result["connection_id"], "erp-ro")
        self.assertEqual(result["table"], "users")

    def test_unknown_disabled_ungranted_deleted_secret_share_one_error(self):
        cases = ["unknown-ro", "reporting-ro"]
        for connection_id in cases:
            with self.subTest(connection_id=connection_id):
                with self.assertRaises(ConnectionUnavailableError) as raised:
                    self.gateway.execute(self.payload(connection_id))
                self.assertEqual(str(raised.exception), UNAVAILABLE_MESSAGE)
        secrets = json.loads((self.config / "secrets.json").read_text())
        secrets["secrets"].pop("erp-ro")
        atomic_write_json(self.config / "secrets.json", secrets, secret=True)
        with self.assertRaises(ConnectionUnavailableError) as raised:
            self.gateway.execute(self.payload())
        self.assertEqual(str(raised.exception), UNAVAILABLE_MESSAGE)

    def test_project_root_mismatch_and_access_path_tampering_fail_closed(self):
        payload = self.payload()
        payload["project_root"] = str(self.root / "other")
        with self.assertRaises(ConnectionUnavailableError):
            self.gateway.execute(payload)
        projects = json.loads((self.config / "projects.json").read_text())
        projects["projects"][self.project_id]["access_path"] = str(self.root / "forged.json")
        atomic_write_json(self.config / "projects.json", projects)
        with self.assertRaises(ConnectionUnavailableError):
            self.gateway.execute(self.payload())

    def test_hot_config_update_is_visible_without_gateway_restart(self):
        connections = json.loads((self.config / "connections.json").read_text())
        connections["connections"]["erp-ro"]["database"] = "updated"
        atomic_write_json(self.config / "connections.json", connections)
        result = self.gateway.execute(self.payload(operation="list_databases"))
        self.assertEqual(result[0]["database"], "updated")

    def test_corrupt_central_config_refuses_new_requests(self):
        (self.config / "projects.json").write_text("{broken", encoding="utf-8")
        with self.assertRaises(ConfigError):
            self.gateway.execute(self.payload())

    def test_query_capacity_released_even_after_errors(self):
        from concurrent.futures import ThreadPoolExecutor

        ready = threading.Barrier(3, timeout=5)
        finish = threading.Event()

        def busy(*_):
            ready.wait()
            finish.wait(5)
            raise MetadataError("Expected fixture failure.")

        with ThreadPoolExecutor(max_workers=2) as pool:
            with mock.patch.object(self.gateway, "_dispatch", side_effect=busy):
                jobs = [pool.submit(self.gateway.execute, self.payload()) for _ in range(2)]
                try:
                    ready.wait()
                    with self.assertRaisesRegex(MetadataError, "busy"):
                        self.gateway.execute(self.payload())
                finally:
                    finish.set()
                for job in jobs:
                    with self.assertRaisesRegex(MetadataError, "fixture"):
                        job.result()
        self.assertEqual(self.gateway.execute(self.payload())[0]["table"], "erp-ro")

    @unittest.skipUnless(HAS_PGLAST, "Requires pglast")
    def test_raw_http_cannot_skip_policy_or_project_authorization(self):
        http = HttpTests()
        self.addCleanup(http.doCleanups)
        factory = mock.Mock()
        gateway = MetadataGateway(self.config, connect_factory=factory)
        server, _ = http.start_server(gateway)
        base = self.payload(operation="query")
        for change, expected in [
            (dict(sql="UPDATE private_marker SET value=1"), 400),
            (dict(sql="SELECT 1; COMMIT"), 400),
            (dict(sql="SELECT 1", skip_policy=True), 400),
            (dict(operation="explain", sql="SELECT 1 INTO private_marker", analyze=True), 400),
            (dict(sql="SELECT 1", connection_id="reporting-ro"), 403),
            (dict(sql="SELECT 1", project_root=str(self.root)), 403),
        ]:
            status, result = http.request(
                server, "POST", "/v2/metadata", json.dumps({**base, **change})
            )
            self.assertEqual(status, expected)
            self.assertNotIn("private_marker", json.dumps(result))
        factory.assert_not_called()
        factory.side_effect = ValueError("private_marker")
        status, result = http.request(
            server, "POST", "/v2/metadata", json.dumps(dict(base, sql="SELECT 1"))
        )
        self.assertEqual(status, 422)
        self.assertNotIn("private_marker", json.dumps(result))
        factory.assert_called_once()


class HttpTests(unittest.TestCase):
    def start_server(self, gateway: object):
        server = MetadataHttpServer(
            ("127.0.0.1", 0),
            gateway,
            instance_token="test-token",
            installation_id="installation-id",
            process_identity="process-id",
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(lambda: thread.join(timeout=5))
        self.addCleanup(server.shutdown)
        return server, thread

    def request(self, server, method, path, body=None, token="test-token"):
        connection = http.client.HTTPConnection(
            "127.0.0.1", server.server_address[1], timeout=5
        )
        headers = {"X-Database-Schema-Bootstrap-Token": token}
        if body is not None:
            headers["Content-Type"] = "application/json"
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        data = json.loads(response.read().decode("utf-8"))
        connection.close()
        return response.status, data

    def test_health_is_token_protected_and_does_not_touch_gateway(self):
        class ExplodingGateway:
            def execute(self, payload):
                raise AssertionError("health must not execute metadata")

        server, _ = self.start_server(ExplodingGateway())
        status, _ = self.request(server, "GET", "/v2/health", token="wrong")
        self.assertEqual(status, 403)
        status, body = self.request(server, "GET", "/v2/health")
        self.assertEqual(status, 200)
        self.assertEqual(body["protocol_version"], 2)
        self.assertEqual(body["installation_id"], "installation-id")
        self.assertEqual(body["process_identity"], "process-id")

    def test_metadata_size_policy_and_error_redaction(self):
        class Gateway:
            def execute(self, payload):
                raise ConnectionUnavailableError("secret-value should never surface")

        server, _ = self.start_server(Gateway())
        status, body = self.request(
            server, "POST", "/v2/metadata", body=b'{"version":2}'
        )
        self.assertEqual(status, 403)
        self.assertEqual(body["error"], "Current project connection is unavailable.")
        self.assertNotIn("secret-value", json.dumps(body))

        connection = http.client.HTTPConnection(
            "127.0.0.1", server.server_address[1], timeout=5
        )
        connection.request(
            "POST",
            "/v2/metadata",
            body=b"x" * (MAX_REQUEST_BYTES + 1),
            headers={"X-Database-Schema-Bootstrap-Token": "test-token"},
        )
        response = connection.getresponse()
        response.read()
        self.assertEqual(response.status, 400)

    def test_graceful_shutdown_requires_exact_body_and_token(self):
        class Gateway:
            def execute(self, payload):
                return []

        server, thread = self.start_server(Gateway())
        status, _ = self.request(
            server, "POST", "/v2/control/shutdown", body=b"{}"
        )
        self.assertEqual(status, 400)
        status, body = self.request(
            server, "POST", "/v2/control/shutdown", body=b'{"version":2}'
        )
        self.assertEqual(status, 200)
        self.assertTrue(body["stopping"])
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())

    def test_client_validates_health_identity_and_v2_metadata(self):
        class Gateway:
            def execute(self, payload):
                return [{"connection_id": payload["connection_id"], "table": "users"}]

        server, _ = self.start_server(Gateway())
        endpoint = f"http://127.0.0.1:{server.server_address[1]}"
        client = MetadataServiceClient(endpoint, instance_token="test-token")
        health = client.health(
            expected_installation_id="installation-id",
            expected_process_identity="process-id",
            expected_pid=os.getpid(),
        )
        self.assertEqual(health["version"], 2)
        result = client.metadata(
            {
                "version": 2,
                "project_id": "p",
                "project_root": "/p",
                "connection_id": "erp-ro",
                "operation": "list_tables",
            }
        )
        self.assertEqual(result[0]["connection_id"], "erp-ro")
        with self.assertRaises(MetadataServiceError):
            client.health(
                expected_installation_id="wrong",
                expected_process_identity="process-id",
                expected_pid=os.getpid(),
            )


class RuntimeStateTests(unittest.TestCase):
    def test_ready_state_is_v2_atomic_and_token_identity_owned(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = pathlib.Path(temporary) / "state" / "service.json"
            write_ready_state(
                path,
                endpoint="http://127.0.0.1:41001",
                port=41001,
                installation_id="installation-id",
                instance_token="token-a",
                process_identity="process-a",
            )
            data = json.loads(path.read_text())
            self.assertEqual(data["version"], 2)
            remove_ready_state_if_owned(
                path, instance_token="token-a", process_identity="wrong"
            )
            self.assertTrue(path.exists())
            remove_ready_state_if_owned(
                path, instance_token="token-a", process_identity="process-a"
            )
            self.assertFalse(path.exists())


class AdapterRoutingTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = pathlib.Path(self.temporary.name)
        self.runtime = self.root / "runtime"
        (self.runtime / "state").mkdir(parents=True)
        self.project = self.root / "project"
        self.project.mkdir()
        self.project_id = "22222222-2222-4222-8222-222222222222"
        access_path = self.project / ACCESS_RELATIVE_PATH
        access_path.parent.mkdir(parents=True)
        atomic_write_json(
            access_path,
            access_document(
                AccessConfig(
                    self.project_id,
                    {"erp-ro": True, "reporting-ro": True},
                    "erp-ro",
                )
            ),
        )
        self.installation_id = "installation-id"
        atomic_write_json(
            self.runtime / "install-state.json",
            {
                "version": 2,
                "installation_id": self.installation_id,
                "runtime_root": str(self.runtime),
                "config_path": str(self.root / "config.toml"),
                "config_block_hash": "hash",
                "python_path": sys.executable,
                "dependency_installation": "completed",
                "managed_files": [],
                "managed_trees": [],
                "installed_at": "now",
            },
        )
        self.payloads: list[dict[str, object]] = []
        self.health_calls: list[str] = []

        payloads = self.payloads
        health_calls = self.health_calls

        class FakeClient:
            def __init__(inner, endpoint, *, instance_token, timeout):
                inner.endpoint = endpoint

            def health(
                inner,
                *,
                expected_installation_id,
                expected_process_identity,
                expected_pid,
            ):
                health_calls.append(expected_process_identity)
                return {"ok": True}

            def metadata(inner, payload):
                payloads.append(payload)
                return [{"connection_id": payload["connection_id"]}]

        self.client_factory = FakeClient

    def write_state(self):
        atomic_write_json(
            self.runtime / "state" / "service.json",
            {
                "version": 2,
                "protocol_version": 2,
                "installation_id": self.installation_id,
                "endpoint": "http://127.0.0.1:41001",
                "port": 41001,
                "pid": 123,
                "instance_token": "token",
                "process_identity": "process-id",
                "started_at": "now",
            },
        )

    def router(self, ensure_runner=None):
        return ProjectMetadataRouter(
            self.runtime,
            project_root_resolver=lambda: self.project,
            client_factory=self.client_factory,
            ensure_runner=ensure_runner,
        )

    def test_active_and_explicit_connection_are_forwarded_with_project_identity(self):
        self.write_state()
        self.router().list_tables()
        self.router().list_databases("reporting-ro")
        self.assertEqual(self.payloads[0]["connection_id"], "erp-ro")
        self.assertEqual(self.payloads[1]["connection_id"], "reporting-ro")
        self.assertEqual(self.payloads[0]["project_id"], self.project_id)
        self.assertNotIn("password", json.dumps(self.payloads))

    def test_disabled_or_unknown_explicit_connection_fails_before_http(self):
        access_path = self.project / ACCESS_RELATIVE_PATH
        atomic_write_json(
            access_path,
            access_document(
                AccessConfig(self.project_id, {"erp-ro": False}, None)
            ),
        )
        self.write_state()
        with self.assertRaises(ProjectRoutingError):
            self.router().list_tables("erp-ro")
        self.assertEqual(self.payloads, [])

    def test_missing_state_runs_ensure_once_then_reloads_state(self):
        calls: list[str] = []

        def ensure(project_root: str, timeout: float):
            calls.append(project_root)
            self.write_state()

        result = self.router(ensure_runner=ensure).list_tables()
        self.assertEqual(result, [{"connection_id": "erp-ro"}])
        self.assertEqual(calls, [os.path.normcase(os.path.abspath(self.project))])

    def test_incomplete_runtime_fails_without_ensure(self):
        state = json.loads((self.runtime / "install-state.json").read_text())
        state["dependency_installation"] = "incomplete"
        atomic_write_json(self.runtime / "install-state.json", state)
        calls: list[str] = []
        with self.assertRaises(ProjectRoutingError):
            self.router(ensure_runner=lambda *_: calls.append("ensure")).list_tables()
        self.assertEqual(calls, [])

    def test_adapter_source_has_no_service_psycopg_or_central_secret_import(self):
        sources = "\n".join(
            (SKILL_ROOT / name).read_text(encoding="utf-8")
            for name in ("mcp_server.py", "project_routing.py", "rpc_client.py")
        )
        self.assertNotIn("import psycopg", sources)
        self.assertNotIn("from service", sources)
        self.assertNotIn("secrets.json", sources)
        self.assertNotIn("connections.json", sources)
        self.assertNotIn("projects.json", sources)


class MCPServerTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipIf(Client is None, "MCP SDK test client is unavailable in this interpreter")
    async def test_exact_six_tools_accept_optional_connection_id(self):
        class FakeClient:
            def list_databases(self, connection_id=None):
                return [{"connection_id": connection_id or "active", "database": "app"}]

            def list_tables(self, connection_id=None):
                return [{"connection_id": connection_id or "active", "table": "users"}]

            def describe_table(self, table, connection_id=None):
                return {"connection_id": connection_id or "active", "table": table}

        server = create_server(FakeClient())
        async with Client(server) as client:
            tools = await client.list_tools()
            result = await client.call_tool(
                "describe_table",
                {"table": "users", "connection_id": "erp-ro"},
            )
        self.assertEqual(
            {tool.name for tool in tools.tools},
            {"list_databases", "list_tables", "describe_table", "query", "explain", "database_stats"},
        )
        for tool in tools.tools:
            self.assertIsNotNone(tool.annotations)
            annotations = tool.annotations.model_dump(
                by_alias=True,
                exclude_none=True,
            )
            self.assertIs(annotations["readOnlyHint"], True)
            self.assertIs(annotations["openWorldHint"], False)
            self.assertNotIn("destructiveHint", annotations)
            self.assertNotIn("idempotentHint", annotations)
        self.assertNotIn("execute_sql", repr(tools))
        self.assertIn("erp-ro", repr(result))

    @unittest.skipUnless(Client is not None and HAS_PGLAST, "Requires MCP and pglast")
    async def test_six_tool_route_with_real_gateway_and_fake_database(self):
        fixture = GatewayTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        http = HttpTests()
        self.addCleanup(http.doCleanups)
        fake = ReadOnlyTests()
        query, explain, stats = (fake.connection() for _ in range(3))
        explain.cursor().fetchone = mock.Mock(side_effect=[("on",), ([{"Plan": {}}],)])
        factory = mock.Mock(side_effect=[query, explain, stats])
        gateway = MetadataGateway(fixture.config, connect_factory=factory)
        server, _ = http.start_server(gateway)
        runtime = AdapterRoutingTests()
        runtime.setUp()
        self.addCleanup(runtime.doCleanups)
        port = server.server_address[1]
        write_ready_state(
            runtime.runtime / "state" / "service.json",
            endpoint=f"http://127.0.0.1:{port}", port=port, installation_id="installation-id",
            instance_token="test-token", process_identity="process-id",
        )
        router = ProjectMetadataRouter(runtime.runtime, project_root_resolver=lambda: fixture.project)
        async with Client(create_server(router)) as client:
            for name, args, expected in [
                ("query", {"sql": "SELECT * FROM public.t", "max_rows": 1}, "truncated"),
                ("explain", {"sql": "SELECT 1", "analyze": True, "buffers": True}, "Plan"),
                ("database_stats", {"category": "indexes", "table": "users"}, "indexes"),
            ]:
                result = await client.call_tool(name, args)
                self.assertIn("erp-ro", repr(result))
                self.assertIn(expected, repr(result))
                self.assertNotIn("erp-secret", repr(result))
        self.assertEqual(factory.call_count, 3)
        self.assertEqual(stats.cursor().stream.call_args.args[1], ("public", "users"))
        self.assertTrue(all(conn.closed and conn.force_rollback for conn in (query, explain, stats)))


class FakeGatewayE2ETests(unittest.TestCase):
    def test_one_gateway_routes_two_git_projects_without_crossing_connections(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = pathlib.Path(temporary)
            runtime = root / "runtime"
            (runtime / "state").mkdir(parents=True)
            installation_id = "e2e-installation"
            atomic_write_json(
                runtime / "install-state.json",
                {
                    "version": 2,
                    "installation_id": installation_id,
                    "runtime_root": str(runtime),
                    "config_path": str(root / "config.toml"),
                    "config_block_hash": "hash",
                    "python_path": sys.executable,
                    "dependency_installation": "completed",
                    "managed_files": [],
                    "managed_trees": [],
                    "installed_at": "now",
                },
            )
            project_a = make_git_project(root, "project-a")
            project_b = make_git_project(root, "project-b")
            project_a_id = "44444444-4444-4444-8444-444444444444"
            project_b_id = "55555555-5555-4555-8555-555555555555"
            for project, project_id, connection_id in (
                (project_a, project_a_id, "project-a-ro"),
                (project_b, project_b_id, "project-b-ro"),
            ):
                access_path = project / ACCESS_RELATIVE_PATH
                access_path.parent.mkdir(parents=True)
                atomic_write_json(
                    access_path,
                    access_document(
                        AccessConfig(
                            project_id,
                            {connection_id: True},
                            connection_id,
                        )
                    ),
                )
            gateway = FakeGatewayServer(
                installation_id=installation_id,
                instance_token="e2e-token",
                process_identity="e2e-process",
                routes={
                    (project_a_id, "project-a-ro"): "project_a_table",
                    (project_b_id, "project-b-ro"): "project_b_table",
                },
            )
            thread = threading.Thread(target=gateway.serve_forever, daemon=True)
            thread.start()
            try:
                port = gateway.server_address[1]
                atomic_write_json(
                    runtime / "state" / "service.json",
                    {
                        "version": 2,
                        "protocol_version": 2,
                        "installation_id": installation_id,
                        "endpoint": f"http://127.0.0.1:{port}",
                        "port": port,
                        "pid": os.getpid(),
                        "instance_token": "e2e-token",
                        "process_identity": "e2e-process",
                        "started_at": "now",
                    },
                )
                router_a = ProjectMetadataRouter(
                    runtime,
                    project_root_resolver=lambda: project_a,
                    ensure_runner=lambda *_: self.fail("gateway should be reused"),
                )
                router_b = ProjectMetadataRouter(
                    runtime,
                    project_root_resolver=lambda: project_b,
                    ensure_runner=lambda *_: self.fail("gateway should be reused"),
                )
                self.assertEqual(router_a.list_tables()[0]["table"], "project_a_table")
                self.assertEqual(router_b.list_tables()[0]["table"], "project_b_table")
                with self.assertRaises(ProjectRoutingError):
                    router_a.list_tables("project-b-ro")
            finally:
                gateway.shutdown()
                gateway.server_close()
                thread.join(timeout=5)


class ControlTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = pathlib.Path(self.temporary.name)
        self.runtime = self.root / "runtime"
        self.control = Control(self.runtime)
        self.project = make_git_project(self.root)

    def add_connection(self, connection_id="erp-ro", password="secret-value"):
        self.control.connection_add(
            connection_id,
            host="db.example.test",
            port=5432,
            database="app",
            connection_database="postgres",
            schema="public",
            user="metadata_reader",
            password=password,
        )

    def test_connection_password_is_separate_and_outputs_are_redacted(self):
        self.add_connection()
        connection_text = (self.runtime / "config" / "connections.json").read_text()
        secret_text = (self.runtime / "config" / "secrets.json").read_text()
        self.assertNotIn("secret-value", connection_text)
        self.assertIn("secret-value", secret_text)
        self.assertNotIn("secret-value", json.dumps(self.control.connection_list()))
        self.assertEqual(self.control.connection_show("erp-ro")["password"], "<redacted>")

    def test_connection_remove_requires_all_project_grants_revoked(self):
        self.add_connection()
        self.control.project_init(str(self.project))
        self.control.project_grant(str(self.project), "erp-ro")
        with self.assertRaises(ControlError):
            self.control.connection_remove("erp-ro")
        self.control.project_revoke(str(self.project), "erp-ro")
        self.control.connection_remove("erp-ro")
        self.assertEqual(self.control.connection_list(), [])

    def test_project_lifecycle_preserves_enabled_active_invariants_and_exclude(self):
        self.add_connection("erp-ro")
        self.add_connection("reporting-ro", "report-secret")
        initialized = self.control.project_init(str(self.project))
        access_path = self.project / ACCESS_RELATIVE_PATH
        exclude = pathlib.Path(
            subprocess.run(
                ["git", "-C", str(self.project), "rev-parse", "--git-path", "info/exclude"],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
        if not exclude.is_absolute():
            exclude = self.project / exclude
        self.assertTrue(access_path.exists())
        self.assertIn(EXCLUDE_START, exclude.read_text())

        access = self.control.project_grant(str(self.project), "erp-ro")
        self.assertFalse(access.connections["erp-ro"])
        access = self.control.project_enable(str(self.project), "erp-ro")
        self.assertEqual(access.active, "erp-ro")
        self.control.project_grant(str(self.project), "reporting-ro")
        self.control.project_enable(str(self.project), "reporting-ro")
        access = self.control.project_use(str(self.project), "reporting-ro")
        self.assertEqual(access.active, "reporting-ro")
        access = self.control.project_disable(str(self.project), "reporting-ro")
        self.assertIsNone(access.active)
        access = self.control.project_revoke(str(self.project), "reporting-ro")
        self.assertNotIn("reporting-ro", access.connections)

        project_id = initialized.project_id
        self.assertEqual(self.control.project_remove(str(self.project)), project_id)
        self.assertFalse(access_path.exists())
        self.assertNotIn(EXCLUDE_START, exclude.read_text())

    def test_exclude_marker_is_idempotent_and_edited_marker_fails_closed(self):
        first = add_exclude_marker("# user rule\n")
        self.assertEqual(add_exclude_marker(first), first)
        self.assertNotIn(EXCLUDE_START, remove_exclude_marker(first))
        with self.assertRaises(ControlError):
            remove_exclude_marker(f"{EXCLUDE_START}\nchanged\n{EXCLUDE_END}\n")

    def test_rebind_requires_confirmation_while_old_root_exists(self):
        initialized = self.control.project_init(str(self.project))
        new_root = make_git_project(self.root, "new-project")
        new_access = new_root / ACCESS_RELATIVE_PATH
        new_access.parent.mkdir(parents=True)
        atomic_write_json(new_access, access_document(initialized))
        with self.assertRaises(ControlError):
            self.control.project_rebind(str(new_root))
        rebound = self.control.project_rebind(
            str(new_root), confirm_old_root=True
        )
        self.assertEqual(rebound.root, os.path.normcase(os.path.abspath(new_root)))

    def test_shared_worktree_exclude_marker_is_removed_only_after_last_project(self):
        subprocess.run(
            [
                "git",
                "-C",
                str(self.project),
                "-c",
                "user.name=database-schema-bootstrap-test",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "--allow-empty",
                "-q",
                "-m",
                "fixture",
            ],
            check=True,
        )
        worktree = self.root / "project-worktree"
        subprocess.run(
            [
                "git",
                "-C",
                str(self.project),
                "worktree",
                "add",
                "-q",
                "--detach",
                str(worktree),
            ],
            check=True,
        )
        first = self.control.project_init(str(self.project))
        second = self.control.project_init(str(worktree))
        exclude = pathlib.Path(
            subprocess.run(
                [
                    "git",
                    "-C",
                    str(self.project),
                    "rev-parse",
                    "--path-format=absolute",
                    "--git-path",
                    "info/exclude",
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
        self.assertIn(EXCLUDE_START, exclude.read_text(encoding="utf-8"))

        self.assertEqual(self.control.project_remove(str(self.project)), first.project_id)
        self.assertIn(EXCLUDE_START, exclude.read_text(encoding="utf-8"))
        self.assertEqual(self.control.project_remove(str(worktree)), second.project_id)
        self.assertNotIn(EXCLUDE_START, exclude.read_text(encoding="utf-8"))

    def test_concurrent_service_ensure_lock_starts_only_once(self):
        counter = 0
        counter_lock = threading.Lock()

        class FakeControl(Control):
            def read_install_state(inner):
                return {
                    "version": 2,
                    "installation_id": "id",
                    "dependency_installation": "completed",
                }

            def _read_service_state(inner):
                state_path = inner.state_root / "service.json"
                if state_path.exists():
                    return {
                        "version": 2,
                        "protocol_version": 2,
                        "installation_id": "id",
                        "endpoint": "http://127.0.0.1:41001",
                        "port": 41001,
                        "pid": os.getpid(),
                        "instance_token": "token",
                        "process_identity": "process",
                        "started_at": "now",
                    }
                return None

            def _healthy_client(inner, state, installation_id, timeout=2.0):
                return object()

            def _start_service(inner, installation_id):
                nonlocal counter
                with counter_lock:
                    counter += 1
                time.sleep(0.1)
                atomic_write_json(
                    inner.state_root / "service.json",
                    {
                        "version": 2,
                        "protocol_version": 2,
                        "installation_id": "id",
                        "endpoint": "http://127.0.0.1:41001",
                        "port": 41001,
                        "pid": os.getpid(),
                        "instance_token": "token",
                        "process_identity": "process",
                        "started_at": "now",
                    },
                )
                return {"status": "running"}

            def service_status(inner):
                return {"status": "running"}

        fake = FakeControl(self.runtime)
        results: list[dict[str, object]] = []
        threads = [
            threading.Thread(target=lambda: results.append(fake.service_ensure()))
            for _ in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(counter, 1)
        self.assertEqual(len(results), 4)

    def test_hook_without_access_or_enabled_connection_skips_service(self):
        class FakeControl(Control):
            def _start_service(self, installation_id):
                raise AssertionError("hook must not start")

        fake = FakeControl(self.runtime)
        result = fake.service_ensure(project_root=str(self.project), hook=True)
        self.assertEqual(result["status"], "skipped")

    def test_session_start_hook_is_silent_but_manual_ensure_prints_json(self):
        calls: list[tuple[str | None, bool]] = []

        class FakeControl:
            def __init__(inner, runtime_root):
                inner.runtime_root = runtime_root

            def service_ensure(inner, *, project_root=None, hook=False):
                calls.append((project_root, hook))
                return {"status": "running", "version": 2}

        with mock.patch.object(control_module, "Control", FakeControl):
            hook_stdout = io.StringIO()
            hook_stdin = io.StringIO(json.dumps({"cwd": str(self.project)}))
            with contextlib.redirect_stdout(hook_stdout), mock.patch.object(
                control_module.sys, "stdin", hook_stdin
            ):
                hook_result = control_module.main(
                    [
                        "--runtime-root",
                        str(self.runtime),
                        "service",
                        "ensure",
                        "--hook",
                    ]
                )
            self.assertEqual(hook_result, 0)
            self.assertEqual(hook_stdout.getvalue(), "")

            manual_stdout = io.StringIO()
            with contextlib.redirect_stdout(manual_stdout):
                manual_result = control_module.main(
                    [
                        "--runtime-root",
                        str(self.runtime),
                        "service",
                        "ensure",
                    ]
                )
            self.assertEqual(manual_result, 0)
            self.assertEqual(json.loads(manual_stdout.getvalue())["status"], "running")

        self.assertEqual(calls, [(str(self.project), True), (None, False)])


class InstallerAndUninstallerTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = pathlib.Path(self.temporary.name)
        self.codex_home = self.root / "codex-home"

    def installer(self):
        return Installer(
            repo_root=ROOT,
            codex_home=self.codex_home,
            python=pathlib.Path(sys.executable),
            skip_dependency_install=True,
        )

    def test_managed_block_uses_dedicated_venv_read_only_approval_and_six_tools(self):
        runtime = self.codex_home / "database-schema-bootstrap"
        block = managed_config_block("11111111-1111-4111-8111-111111111111", runtime, venv_python(runtime))
        self.assertIn(str(venv_python(runtime)), block)
        self.assertIn('enabled_tools = ["list_databases", "list_tables", "describe_table", "query", "explain", "database_stats"]', block)
        self.assertIn('default_tools_approval_mode = "writes"', block)
        self.assertNotIn('"approve"', block)
        self.assertNotIn("tool_approval_modes", block)
        self.assertIn("[[hooks.SessionStart]]", block)
        self.assertNotIn("SessionEnd", block)

        old_block = block.replace('default_tools_approval_mode = "writes"\n', "").replace(
            ', "query", "explain", "database_stats"', ""
        )
        old_block_with_state, hook_state = with_codex_hook_state(
            old_block,
            "/home/example/.codex/config.toml",
            "/home/example/.codex-env/.codex-zy/config.toml",
        )
        old_content = (
            'approvals_reviewer = "auto"\n'
            "user_setting = true\n\n"
            + old_block_with_state
            + '\n\n[features]\nexample = "preserved"\n'
        )
        content = replace_managed_config(old_content, block)
        installation_id, parsed = inspect_managed_config(content)
        self.assertEqual(installation_id, "11111111-1111-4111-8111-111111111111")
        self.assertEqual(parsed, block)
        self.assertEqual(content.count("database-schema-bootstrap v2 managed id="), 2)
        self.assertIn('approvals_reviewer = "auto"', content)
        self.assertIn("user_setting = true", content)
        self.assertIn('[features]\nexample = "preserved"', content)
        self.assertNotIn(old_block, content)
        self.assertIn(hook_state, content)
        self.assertLess(content.index(block), content.index(hook_state))

    def rewritten_config(self, block, neighboring=""):
        lines = block.splitlines()
        table_end = lines.index("[[hooks.SessionStart]]")
        settings = {s.split(" = ")[0]: s for s in lines[2:table_end] if s}
        return "\n".join([
            'model = "keep"', "", lines[1], settings["command"], settings["args"],
            "startup_timeout_sec = 30.0", "tool_timeout_sec = 30.0",
            settings["default_tools_approval_mode"], settings["enabled_tools"],
            "", neighboring, *lines[table_end:], "", "[hooks.state]", "",
        ])

    def test_recover_missing_start_with_original_hash_and_preserve_other_mcp(self):
        runtime = self.installer().install()
        config = self.codex_home / "config.toml"
        state_path = runtime / "install-state.json"
        state = json.loads(state_path.read_text())
        _, block = inspect_managed_config(config.read_text())
        old = block.replace(', "query", "explain", "database_stats"', "")
        state["config_block_hash"] = hashlib.sha256(old.encode()).hexdigest()
        atomic_write_json(state_path, state)
        neighbor = '[mcp_servers.other]\nurl = "https://example.test"\n'
        rewritten = self.rewritten_config(old, neighbor)
        config.write_text(rewritten)
        with self.assertRaises(InstallError):
            inspect_managed_config(rewritten)
        self.installer().install()
        result = config.read_text()
        self.assertEqual(inspect_managed_config(result)[1], block)
        self.assertIn(neighbor, result)
        self.assertIn("[hooks.state]", result)
        self.assertEqual(tomllib.loads(result)["model"], "keep")

    def test_recovery_rejects_tampering_and_missing_ownership(self):
        runtime = self.installer().install()
        config = self.codex_home / "config.toml"
        owner, block = inspect_managed_config(config.read_text())
        content = self.rewritten_config(block)
        for edited in (
            content.replace("30.0", "31.0"),
            content.replace("enabled_tools =", "enabled = false\nenabled_tools ="),
            content.replace('"writes"', '"approve"'),
            content.replace("command =", "unowned = true\ncommand =", 1),
            content.replace(owner, str(uuid.uuid4())),
            content.replace("mcp_server.py", "untrusted.py"),
            content.replace('type = "command"', 'type = "unexpected"'),
            content.replace("# <<<", "# >>>"),
            content + block.splitlines()[-1],
        ):
            config.write_text(edited)
            with self.assertRaises(InstallError):
                self.installer().install()
            self.assertEqual(config.read_text(), edited)
        (runtime / "install-state.json").unlink()
        config.write_text(content)
        with self.assertRaises(InstallError):
            self.installer().install()

    def test_sync_validates_all_homes_before_writing_and_is_idempotent(self):
        installer = self.installer()
        runtime = installer.install()
        state_path = runtime / "install-state.json"
        state = json.loads(state_path.read_text())
        main = self.codex_home / "config.toml"
        primary = main.read_text()
        _, block = inspect_managed_config(primary)
        old = block.replace(', "query", "explain", "database_stats"', "")
        homes = [self.root / "a", self.root / "b"]
        for home in homes:
            home.mkdir()
        first, second = [home / "config.toml" for home in homes]
        before = ('model = "first"\n' + old + "\n").replace("\n", "\r\n").encode()
        first.write_bytes(before)
        second.write_text(old.replace("mcp_server.py", "other.py"))
        with self.assertRaises(InstallError):
            installer.sync_configs(homes)
        state["dependency_installation"] = "completed"
        atomic_write_json(state_path, state)
        with self.assertRaises(InstallError):
            installer.sync_configs(homes)
        self.assertEqual(first.read_bytes(), before)
        second.write_text(self.rewritten_config(old, '[mcp_servers.other]\nurl = "keep"\n'))
        original_second = second.read_bytes()
        def fail_second(path, data):
            if path == second:
                raise OSError("write failed")
            path.write_bytes(data)
        with mock.patch("install.atomic_write_bytes", side_effect=fail_second):
            with self.assertRaises(OSError):
                installer.sync_configs(homes)
        self.assertEqual(first.read_bytes(), before)
        self.assertEqual(second.read_bytes(), original_second)
        self.assertEqual(installer.sync_configs(homes), [first, second])
        self.assertEqual(installer.sync_configs(homes), [])
        self.assertIn(b'\r\n', first.read_bytes())
        self.assertEqual(tomllib.loads(first.read_text())["model"], "first")
        self.assertEqual(tomllib.loads(second.read_text())["mcp_servers"]["other"]["url"], "keep")
        for path in (first, second):
            self.assertEqual(inspect_managed_config(path.read_text())[1], block)
        self.assertEqual(main.read_text(), primary)
        self.assertTrue(all(not (h / runtime.name).exists() for h in homes))

    def test_concurrent_user_config_edit_is_not_overwritten(self):
        installer = self.installer()
        self.codex_home.mkdir()
        path = self.codex_home / "config.toml"
        def update(*_):
            path.write_text('model = "concurrent"\n')
        with mock.patch.object(installer, "_validate_staged_config", side_effect=update):
            with self.assertRaisesRegex(InstallError, "changed during staging"):
                installer.install()
        self.assertEqual(path.read_text(), 'model = "concurrent"\n')
        self.assertFalse(installer.runtime_root.exists())

    @unittest.skipIf(os.name == "nt", "POSIX shell launcher")
    def test_explicit_python_overrides_foreign_codex_python(self):
        result = subprocess.run(
            ["sh", str(CONTROL_ROOT / "install.sh"), "--python", sys.executable, "--help"],
            env={**os.environ, "CODEX_PYTHON": "missing-foreign-launcher"},
            text=True, capture_output=True,
        )
        self.assertEqual(result.returncode, 0)
        self.assertIn("--sync-configs", result.stdout)

    def test_upgrade_accepts_and_relocates_codex_hook_trust_state(self):
        runtime = self.installer().install()
        config_path = self.codex_home / "config.toml"
        content = config_path.read_text()
        _, block = inspect_managed_config(content)
        self.assertIsNotNone(block)
        block_with_state, hook_state = with_codex_hook_state(
            block,
            str(config_path),
        )
        config_path.write_text(content.replace(block, block_with_state, 1))

        self.installer().install()

        upgraded = config_path.read_text()
        _, upgraded_block = inspect_managed_config(upgraded)
        self.assertIsNotNone(upgraded_block)
        self.assertNotIn("[hooks.state]", upgraded_block)
        self.assertIn(hook_state, upgraded)
        self.assertLess(upgraded.index(upgraded_block), upgraded.index(hook_state))
        self.assertTrue(runtime.exists())

    def test_remove_managed_block_preserves_following_hook_state_and_toml(self):
        runtime = self.codex_home / "database-schema-bootstrap"
        block = managed_config_block(
            "11111111-1111-4111-8111-111111111111",
            runtime,
            venv_python(runtime),
        )
        _, hook_state = with_codex_hook_state(
            block,
            "/home/example/.codex/config.toml",
        )
        content = (
            "user_setting = true\n\n"
            + block
            + "\n\n"
            + hook_state
            + '\n\n[features]\nexample = "preserved"\n'
        )

        cleaned = remove_managed_config(content)

        self.assertNotIn("database-schema-bootstrap v2 managed", cleaned)
        self.assertIn(hook_state, cleaned)
        self.assertIn('[features]\nexample = "preserved"', cleaned)
        parsed = tomllib.loads(cleaned)
        self.assertIs(parsed["user_setting"], True)
        self.assertEqual(parsed["features"]["example"], "preserved")

    def test_unknown_hook_state_field_still_blocks_upgrade(self):
        runtime = self.installer().install()
        config_path = self.codex_home / "config.toml"
        content = config_path.read_text()
        _, block = inspect_managed_config(content)
        self.assertIsNotNone(block)
        block_with_state, _ = with_codex_hook_state(block, str(config_path))
        config_path.write_text(
            content.replace(
                block,
                block_with_state.replace(
                    "enabled = true",
                    'enabled = true\ncommand = "unexpected"',
                ),
                1,
            )
        )

        with self.assertRaises(InstallError):
            self.installer().install()
        self.assertTrue(runtime.exists())

    def test_legacy_v1_uninstaller_keeps_credentials_before_core_mutation(self):
        source = (
            CONTROL_ROOT / "legacy-uninstall-v1.ps1"
        ).read_text(encoding="utf-8-sig")
        credential_delete = source.index(
            "Remove-DsbWindowsCredential -Target $credentialItem.Target"
        )
        service_stop = source.index(
            "Stop-DsbRecordedProjectServices -RuntimeRoot $effectiveRuntimeRoot"
        )
        config_delete = source.index(
            "Write-DsbAtomicUtf8File -Path $configItem.Target",
            credential_delete,
        )
        self.assertLess(credential_delete, service_stop)
        self.assertLess(credential_delete, config_delete)

    def test_skip_install_creates_dedicated_incomplete_runtime_and_preserves_user_config(self):
        self.codex_home.mkdir()
        (self.codex_home / "config.toml").write_text("user_setting = true\n")
        runtime = self.installer().install()
        state = json.loads((runtime / "install-state.json").read_text())
        self.assertEqual(state["dependency_installation"], "incomplete")
        self.assertTrue(venv_python(runtime).is_file())
        self.assertIn("user_setting = true", (self.codex_home / "config.toml").read_text())
        self.assertIn(str(venv_python(runtime)), (self.codex_home / "config.toml").read_text())
        result = subprocess.run(
            [
                str(venv_python(runtime)),
                "-B",
                str(runtime / "adapter" / "mcp_server.py"),
                "--runtime-root",
                str(runtime),
                "--self-check",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 1)
        self.assertNotIn("Traceback", result.stderr)

    def test_v1_state_or_marker_blocks_v2_without_mutation(self):
        runtime = self.codex_home / "database-schema-bootstrap"
        runtime.mkdir(parents=True)
        (runtime / "install-state.json").write_text('{"version":1}')
        with self.assertRaises(InstallError) as raised:
            self.installer().install()
        self.assertIn("legacy-uninstall-v1.ps1", str(raised.exception))
        self.assertEqual((runtime / "install-state.json").read_text(), '{"version":1}')

    def test_staging_failure_leaves_existing_v2_runtime_and_config_usable(self):
        runtime = self.installer().install()
        state_before = (runtime / "install-state.json").read_bytes()
        config_before = (self.codex_home / "config.toml").read_bytes()
        installer = self.installer()
        with mock.patch.object(
            installer, "_create_venv", side_effect=InstallError("staging failed")
        ):
            with self.assertRaises(InstallError):
                installer.install()
        self.assertEqual((runtime / "install-state.json").read_bytes(), state_before)
        self.assertEqual((self.codex_home / "config.toml").read_bytes(), config_before)

    def test_ordinary_uninstall_preserves_connection_data_and_all_removes_it(self):
        runtime = self.installer().install()
        config_path = self.codex_home / "config.toml"
        config_content = config_path.read_text()
        _, config_block = inspect_managed_config(config_content)
        self.assertIsNotNone(config_block)
        block_with_state, hook_state = with_codex_hook_state(
            config_block,
            str(config_path),
        )
        config_path.write_text(
            config_content.replace(config_block, block_with_state, 1)
        )
        connections = json.loads((runtime / "config" / "connections.json").read_text())
        connections["connections"]["erp-ro"] = connection_to_json(profile())
        atomic_write_json(runtime / "config" / "connections.json", connections)
        secrets = {"version": 2, "secrets": {"erp-ro": {"password": "secret-value"}}}
        atomic_write_json(runtime / "config" / "secrets.json", secrets, secret=True)

        report = Uninstaller(self.codex_home).uninstall(set(DEFAULT_CATEGORIES))
        self.assertTrue((runtime / "config" / "connections.json").exists())
        self.assertTrue((runtime / "config" / "secrets.json").exists())
        uninstalled_config = config_path.read_text()
        self.assertNotIn("database-schema-bootstrap v2 managed", uninstalled_config)
        self.assertIn(hook_state, uninstalled_config)
        self.assertTrue(report)

        Uninstaller(self.codex_home).uninstall(set(ALL_CATEGORIES))
        self.assertFalse(runtime.exists())

    def test_modified_managed_config_blocks_runtime_deletion(self):
        runtime = self.installer().install()
        config = self.codex_home / "config.toml"
        config.write_text(config.read_text().replace("tool_timeout_sec = 30", "tool_timeout_sec = 31"))
        with self.assertRaises(Exception):
            Uninstaller(self.codex_home).uninstall(set(DEFAULT_CATEGORIES))
        self.assertTrue(runtime.exists())

    @unittest.skipUnless(sys.platform == "linux", "Linux /proc check")
    def test_only_proven_unrelated_linux_process_can_be_excluded(self):
        installer = self.installer()
        runtime = installer.runtime_root
        python = venv_python(runtime)
        python.parent.mkdir(parents=True)
        python.touch()
        proc = self.root / "proc"
        process = proc / "1234"
        process.mkdir(parents=True)
        record = dict(pid=1234, process_identity=str(uuid.uuid4()), reason="health-or-identity-mismatch")
        executable = process / "exe"
        other = self.root / "other"
        other.touch()
        executable.symlink_to(other)
        with mock.patch("install.pathlib.Path", return_value=proc):
            self.assertFalse(_unrelated_linux_process(record, runtime))
            for evidence in (str(runtime), "--process-identity", record["process_identity"]):
                (process / "cmdline").write_bytes(b"other\0" + evidence.encode() + b"\0")
                self.assertFalse(_unrelated_linux_process(record, runtime))
            (process / "cmdline").write_bytes(b"other\0")
            self.assertTrue(_unrelated_linux_process(record, runtime))
            self.assertFalse(_unrelated_linux_process(dict(record, process_identity=None), runtime))
            self.assertFalse(_unrelated_linux_process(dict(record, reason="shutdown-timeout"), runtime))
            executable.unlink()
            executable.symlink_to(python)
            self.assertFalse(_unrelated_linux_process(record, runtime))

    def test_unverifiable_orphan_blocks_uninstall_before_any_mutation(self):
        runtime = self.installer().install()
        config_before = (self.codex_home / "config.toml").read_bytes()
        atomic_write_json(
            runtime / "state" / "orphans.json",
            {
                "version": 2,
                "orphans": [
                    {
                        "record_id": "fixture",
                        "pid": None,
                        "process_identity": None,
                        "reason": "state-invalid",
                        "observed_at": "fixture",
                        "unverifiable": True,
                    }
                ],
            },
            secret=True,
        )
        with self.assertRaises(UninstallError):
            Uninstaller(self.codex_home).uninstall(set(DEFAULT_CATEGORIES))
        with self.assertRaisesRegex(InstallError, "unverifiable"):
            self.installer().install()
        self.assertEqual((self.codex_home / "config.toml").read_bytes(), config_before)
        self.assertTrue((runtime / "install-state.json").exists())


if __name__ == "__main__":
    unittest.main()
