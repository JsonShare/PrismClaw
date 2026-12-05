from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from prismclaw.persistence import sql_runner

REPO_ROOT = Path(__file__).resolve().parents[3]
EXTENSIONS_SQL = REPO_ROOT / "deploy" / "postgres" / "extensions.sql"


@pytest.fixture(autouse=True)
def restore_applied_cache() -> Iterator[None]:
    previous = sql_runner._APPLIED.copy()
    sql_runner._APPLIED.clear()
    yield
    sql_runner._APPLIED.clear()
    sql_runner._APPLIED.update(previous)


class _RecordingExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, dict[str, Any] | None]] = []

    async def execute(self, statement: Any, params: dict[str, Any] | None = None) -> list:
        self.calls.append((statement, params))
        return []


def _patch_connection(monkeypatch: pytest.MonkeyPatch, executor: _RecordingExecutor) -> None:
    @asynccontextmanager
    async def fake_connection(target: object) -> Iterator[_RecordingExecutor]:
        yield executor

    monkeypatch.setattr(sql_runner, "_connection", fake_connection)


def test_split_sql_preserves_quoted_and_dollar_quoted_semicolons() -> None:
    statements = sql_runner.split_sql(
        """
        SELECT ';';
        CREATE FUNCTION f() RETURNS TEXT AS $func$
        BEGIN
            RETURN ';';
        END;
        $func$ LANGUAGE plpgsql;
        SELECT 1;
        """
    )

    assert len(statements) == 3
    assert statements[0] == "SELECT ';'"
    assert "RETURN ';';" in statements[1]
    assert statements[2] == "SELECT 1"


async def test_schema_cache_distinguishes_databases_and_checks_session_factory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sql_dir = tmp_path / "deploy" / "sql"
    sql_dir.mkdir(parents=True)
    (sql_dir / "001_a.sql").write_text("SELECT 1;", encoding="utf-8")
    monkeypatch.setattr(sql_runner, "CORE_SQL_DIR", sql_dir)

    engine_a = create_async_engine("postgresql+asyncpg://user:pass@localhost/db_a")
    engine_b = create_async_engine("postgresql+asyncpg://user:pass@localhost/db_b")
    factory_a = async_sessionmaker(engine_a)
    calls = []

    async def fake_execute(target, statements, lock_name, *, check_extensions) -> None:
        calls.append((target, statements, lock_name, check_extensions))

    monkeypatch.setattr(sql_runner, "_execute", fake_execute)

    await sql_runner.apply_core_schema(factory_a)
    await sql_runner.apply_core_schema(engine_a)
    await sql_runner.apply_core_schema(engine_b)

    assert len(calls) == 2
    assert calls[0][0] is factory_a
    assert calls[1][0] is engine_b
    assert all(call[3] for call in calls)
    assert all(call[2] == "core:001_a.sql" for call in calls)

    await engine_a.dispose()
    await engine_b.dispose()


def test_core_schema_contains_static_memory_objects() -> None:
    schema = (sql_runner.CORE_SQL_DIR / "001_core.sql").read_text(encoding="utf-8")
    memory_start = schema.index("-- ── 记忆")
    memory_end = schema.index("-- ── 消息中心")
    memory_schema = schema[memory_start:memory_end]
    statements = sql_runner.split_sql(memory_schema)

    # 21 = 原有 19 张 + 消息中心 2 张（pc_notifications / pc_notification_reads）
    assert sum(stmt.startswith("CREATE TABLE") for stmt in sql_runner.split_sql(schema)) == 21
    assert schema.count("VECTOR(1024)") == 3
    assert "VECTOR{" not in schema
    assert len(statements) == 25
    assert sum(stmt.startswith("CREATE TABLE") for stmt in statements) == 6
    assert (
        sum(stmt.startswith(("CREATE INDEX", "CREATE UNIQUE INDEX")) for stmt in statements) == 16
    )
    assert sum(stmt.startswith("DO $$") for stmt in statements) == 3
    assert sum("USING hnsw" in stmt for stmt in statements) == 2


def test_core_schema_has_no_create_extension() -> None:
    schema = (sql_runner.CORE_SQL_DIR / "001_core.sql").read_text(encoding="utf-8")
    statements = sql_runner.split_sql(schema)

    assert not any(re.match(r"(?is)^create\s+extension\b", stmt) for stmt in statements)


def test_extensions_script_has_exactly_four_create_extension_statements() -> None:
    statements = sql_runner.split_sql(EXTENSIONS_SQL.read_text(encoding="utf-8"))

    assert len(statements) == 4
    assert all(stmt.startswith("CREATE EXTENSION") for stmt in statements)


async def test_apply_package_sql_runs_files_in_name_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("002_b.sql", "001_a.sql", "010_c.sql"):
        (tmp_path / name).write_text("SELECT 1;", encoding="utf-8")
    calls = []

    async def fake_apply_file(
        target, path, *, lock_name, required, check_extensions=False
    ) -> None:
        calls.append((path.name, lock_name, required, check_extensions))

    monkeypatch.setattr(sql_runner, "_apply_file", fake_apply_file)

    count = await sql_runner.apply_package_sql(
        "target", tmp_path, scope="domain:demo", required=False
    )

    assert count == 3
    assert [name for name, *_ in calls] == ["001_a.sql", "002_b.sql", "010_c.sql"]
    assert calls[0][1] == "domain:demo:001_a.sql"
    assert all(not call[3] for call in calls)


async def test_apply_package_sql_required_missing_or_empty(tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()

    with pytest.raises(FileNotFoundError):
        await sql_runner.apply_package_sql(
            "target", tmp_path / "missing", scope="core", required=True
        )
    with pytest.raises(FileNotFoundError):
        await sql_runner.apply_package_sql("target", empty, scope="core", required=True)

    assert (
        await sql_runner.apply_package_sql(
            "target", tmp_path / "missing", scope="domain:demo", required=False
        )
        == 0
    )
    assert (
        await sql_runner.apply_package_sql(
            "target", empty, scope="domain:demo", required=False
        )
        == 0
    )


async def test_execute_checks_extensions_before_any_statement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executor = _RecordingExecutor()
    _patch_connection(monkeypatch, executor)

    async def fake_ensure(executor: object) -> None:
        raise RuntimeError("PostgreSQL 缺少必需扩展：vector")

    monkeypatch.setattr(sql_runner, "_ensure_extensions", fake_ensure)

    with pytest.raises(RuntimeError, match="缺少必需扩展"):
        await sql_runner._execute(
            "target",
            ["SELECT 1;", "SELECT 2;"],
            "core:001_core.sql",
            check_extensions=True,
        )

    assert len(executor.calls) == 1
    assert executor.calls[0][1] == {"key": "prismclaw:schema:core:001_core.sql"}


async def test_execute_rejects_create_extension_before_any_statement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executor = _RecordingExecutor()
    _patch_connection(monkeypatch, executor)

    async def fake_ensure(executor: object) -> None:
        return None

    monkeypatch.setattr(sql_runner, "_ensure_extensions", fake_ensure)

    with pytest.raises(RuntimeError, match="extensions.sql"):
        await sql_runner._execute(
            "target",
            ["SELECT 1;", "CREATE EXTENSION IF NOT EXISTS vector CASCADE;"],
            "core:001_core.sql",
            check_extensions=True,
        )

    assert len(executor.calls) == 1


async def test_execute_domain_sql_does_not_check_extensions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executor = _RecordingExecutor()
    _patch_connection(monkeypatch, executor)

    async def fake_ensure(executor: object) -> None:
        raise AssertionError("域 SQL 不应校验扩展")

    monkeypatch.setattr(sql_runner, "_ensure_extensions", fake_ensure)

    await sql_runner._execute(
        "target", ["SELECT 1;"], "domain:demo:001_a.sql", check_extensions=False
    )

    assert len(executor.calls) == 2
    assert executor.calls[0][1] == {"key": "prismclaw:schema:domain:demo:001_a.sql"}


async def test_apply_domain_sql_delegates_with_domain_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = []

    async def fake_package_sql(
        target, sql_dir, *, scope, required, check_extensions=False
    ) -> int:
        calls.append((target, sql_dir, scope, required, check_extensions))
        return 1

    class FakeBundle:
        name = "demo"

    monkeypatch.setattr(sql_runner, "domain_sql_dir", lambda bundle: tmp_path)
    monkeypatch.setattr(sql_runner, "apply_package_sql", fake_package_sql)

    assert await sql_runner.apply_domain_sql("target", FakeBundle()) == 1
    assert calls[0][2] == "domain:demo"
    assert calls[0][3] is False


async def test_memory_backend_uses_core_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prismclaw.persistence.memory import _schema_mixin
    from prismclaw.persistence.memory.postgres import PostgresMemoryBackend

    engine = create_async_engine("postgresql+asyncpg://user:pass@localhost/memory_db")
    calls = []

    async def fake_apply(target) -> None:
        calls.append(target)

    monkeypatch.setattr(_schema_mixin, "apply_core_schema", fake_apply)
    backend = PostgresMemoryBackend(engine)
    await backend._init_db()
    await backend._init_db()

    assert calls == [engine]
    await backend.close()
