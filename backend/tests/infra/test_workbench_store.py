"""工作台元数据信封存储层测试（``schema/content/workbench.py`` + ``infra/workbench_store.py``）。

覆盖设计稿 §4.1/§4.7/§9 的核心契约：四态读取、原子写保留未知字段、
进程内写锁互斥、扫描过滤、信封校验规则（name/domain/data.schemaVersion）。
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from prismclaw.infra.workbench_store import (
    envelope_path,
    load_envelope,
    scan_envelopes,
    workbench_write_lock,
    write_envelope_atomic,
)
from prismclaw.infra.workspace_paths import WORKBENCH_META_FILENAME
from prismclaw.schema.content.workbench import (
    ENVELOPE_CORRUPT_JSON,
    ENVELOPE_DATA_TOO_LARGE,
    ENVELOPE_INVALID,
    ENVELOPE_NAME_MAX,
    ENVELOPE_SCHEMA_VERSION,
    EnvelopeValidationError,
    WorkbenchEnvelope,
    is_future_envelope,
    migrate_envelope,
    validate_envelope,
)


def _env(wid: str = "article-1a2b3c4d", **overrides: object) -> dict[str, object]:
    env: dict[str, object] = {
        "schemaVersion": ENVELOPE_SCHEMA_VERSION,
        "id": wid,
        "domain": "personal",
        "name": "标题",
        "status": "active",
        "owner": "",
        "createdAt": "2026-01-01T00:00:00",
        "updatedAt": "2026-01-01T00:00:00",
        "archivedAt": None,
        "data": {"schemaVersion": 1, "templateId": "classic"},
    }
    env.update(overrides)
    return env


def _write_raw(ws_dir: Path, content: str) -> None:
    ws_dir.mkdir(parents=True, exist_ok=True)
    (ws_dir / WORKBENCH_META_FILENAME).write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# load_envelope 四态
# ---------------------------------------------------------------------------


def test_load_envelope_missing(tmp_path: Path) -> None:
    result = load_envelope(tmp_path)
    assert result.status == "missing"
    assert result.envelope is None
    assert result.raw is None


def test_load_envelope_ok(tmp_path: Path) -> None:
    raw = _env()
    _write_raw(tmp_path, json.dumps(raw, ensure_ascii=False))
    result = load_envelope(tmp_path)
    assert result.status == "ok"
    assert result.envelope is not None
    assert result.envelope.id == "article-1a2b3c4d"
    assert result.raw == raw


def test_load_envelope_corrupt_json(tmp_path: Path) -> None:
    _write_raw(tmp_path, "{not json")
    result = load_envelope(tmp_path)
    assert result.status == "corrupt"
    assert result.error_code == ENVELOPE_CORRUPT_JSON
    assert result.raw is None


def test_load_envelope_corrupt_schema(tmp_path: Path) -> None:
    raw = _env()
    del raw["name"]
    _write_raw(tmp_path, json.dumps(raw, ensure_ascii=False))
    result = load_envelope(tmp_path)
    assert result.status == "corrupt"
    assert result.error_code == ENVELOPE_INVALID
    assert result.raw == raw


def test_load_envelope_future_keeps_raw(tmp_path: Path) -> None:
    raw = _env(schemaVersion=ENVELOPE_SCHEMA_VERSION + 1)
    _write_raw(tmp_path, json.dumps(raw, ensure_ascii=False))
    result = load_envelope(tmp_path)
    assert result.status == "future"
    assert result.envelope is None
    assert result.raw == raw


def test_load_envelope_corrupt_invalid_utf8(tmp_path: Path) -> None:
    (tmp_path / WORKBENCH_META_FILENAME).write_bytes(b"\xff\xfe\x00")
    result = load_envelope(tmp_path)
    assert result.status == "corrupt"
    assert result.error_code == ENVELOPE_CORRUPT_JSON


@pytest.mark.parametrize("version", ["2", 2.0, True])
def test_load_envelope_corrupt_non_int_schema_version(tmp_path: Path, version: object) -> None:
    """pydantic lax 强转不能把 "2"/2.0/True 变成合法信封（否则绕过 future 保护）。"""
    _write_raw(tmp_path, json.dumps(_env(schemaVersion=version), ensure_ascii=False))
    result = load_envelope(tmp_path)
    assert result.status == "corrupt"
    assert result.error_code == ENVELOPE_INVALID


# ---------------------------------------------------------------------------
# write_envelope_atomic
# ---------------------------------------------------------------------------


def test_write_envelope_atomic_preserves_extras_and_cleans_tmp(tmp_path: Path) -> None:
    env = validate_envelope(_env(**{"x-extra": {"keep": True}}))
    write_envelope_atomic(tmp_path, env)

    on_disk = json.loads(envelope_path(tmp_path).read_text(encoding="utf-8"))
    assert on_disk["x-extra"] == {"keep": True}
    assert on_disk["id"] == "article-1a2b3c4d"
    assert [p.name for p in tmp_path.iterdir()] == [WORKBENCH_META_FILENAME]


# ---------------------------------------------------------------------------
# workbench_write_lock
# ---------------------------------------------------------------------------


def test_workbench_write_lock_serializes(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ws"
    ws_dir.mkdir()
    active = 0
    max_active = 0
    guard = threading.Lock()

    def worker() -> None:
        nonlocal active, max_active
        with workbench_write_lock(ws_dir):
            with guard:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.02)
            with guard:
                active -= 1

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert max_active == 1


# ---------------------------------------------------------------------------
# scan_envelopes
# ---------------------------------------------------------------------------


def test_scan_envelopes_skips_missing_and_filters_domain(tmp_path: Path) -> None:
    root = tmp_path / "user"
    (root / "default").mkdir(parents=True)
    (root / "sessions").mkdir()
    (root / "empty-ws").mkdir()
    _write_raw(root / "article-11111111", json.dumps(_env("article-11111111")))
    _write_raw(
        root / "case-22222222",
        json.dumps(_env("case-22222222", domain="legal", name="案件")),
    )
    _write_raw(root / "broken-33333333", "{")

    all_entries = scan_envelopes(root)
    assert sorted(e.id for e in all_entries) == [
        "article-11111111",
        "broken-33333333",
        "case-22222222",
    ]

    personal = scan_envelopes(root, domain="personal")
    assert [e.id for e in personal] == ["article-11111111"]

    legal = scan_envelopes(root, domain="legal")
    assert [e.id for e in legal] == ["case-22222222"]

    # 空串等同不过滤（避免把 domain="" 当过滤条件返回空列表）
    assert len(scan_envelopes(root, domain="")) == 3


# ---------------------------------------------------------------------------
# 信封校验规则
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    ["", "   ", "a" * (ENVELOPE_NAME_MAX + 1), "a\nb", "a\tb"],
)
def test_validate_envelope_rejects_bad_name(name: str) -> None:
    with pytest.raises(EnvelopeValidationError) as exc_info:
        validate_envelope(_env(name=name))
    assert exc_info.value.code == ENVELOPE_INVALID


@pytest.mark.parametrize("name", ["标题：Hello, World! 🎉", "a" * ENVELOPE_NAME_MAX])
def test_validate_envelope_accepts_printable_name(name: str) -> None:
    env = validate_envelope(_env(name=name))
    assert env.name == name


@pytest.mark.parametrize("domain", ["Personal", "1abc", "", "a-b", "a b"])
def test_validate_envelope_rejects_bad_domain(domain: str) -> None:
    with pytest.raises(EnvelopeValidationError) as exc_info:
        validate_envelope(_env(domain=domain))
    assert exc_info.value.code == ENVELOPE_INVALID


@pytest.mark.parametrize("data_version", ["1", True, 1.5, None])
def test_validate_envelope_rejects_non_int_data_version(data_version: object) -> None:
    with pytest.raises(EnvelopeValidationError) as exc_info:
        validate_envelope(_env(data={"schemaVersion": data_version}))
    assert exc_info.value.code == ENVELOPE_INVALID


@pytest.mark.parametrize("version", ["2", 2.0, True, 0])
def test_validate_envelope_rejects_non_int_schema_version(version: object) -> None:
    with pytest.raises(EnvelopeValidationError) as exc_info:
        validate_envelope(_env(schemaVersion=version))
    assert exc_info.value.code == ENVELOPE_INVALID


def test_validate_envelope_data_size_only_checked_when_limit_given() -> None:
    raw = _env(data={"schemaVersion": 1, "blob": "x" * 200})
    # 读路径不传上限：不因默认上限误判
    assert validate_envelope(raw).data["blob"] == "x" * 200
    with pytest.raises(EnvelopeValidationError) as exc_info:
        validate_envelope(raw, data_max_bytes=64)
    assert exc_info.value.code == ENVELOPE_DATA_TOO_LARGE


def test_is_future_envelope() -> None:
    assert is_future_envelope({"schemaVersion": ENVELOPE_SCHEMA_VERSION + 1}) is True
    assert is_future_envelope({"schemaVersion": ENVELOPE_SCHEMA_VERSION}) is False
    assert is_future_envelope({"schemaVersion": True}) is False
    assert is_future_envelope({}) is False


def test_migrate_envelope_identity_for_v1() -> None:
    raw = _env()
    assert migrate_envelope(raw) == raw


def test_migrate_envelope_rejects_non_increasing_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from prismclaw.schema.content import workbench as wb

    monkeypatch.setitem(wb._MIGRATIONS, 1, lambda raw: {**raw, "schemaVersion": 1})
    with pytest.raises(EnvelopeValidationError) as exc_info:
        migrate_envelope(_env())
    assert exc_info.value.code == ENVELOPE_INVALID


def test_migrate_envelope_rejects_non_mapping_result(monkeypatch: pytest.MonkeyPatch) -> None:
    from prismclaw.schema.content import workbench as wb

    monkeypatch.setitem(wb._MIGRATIONS, 1, lambda raw: ["not", "mapping"])
    with pytest.raises(EnvelopeValidationError) as exc_info:
        migrate_envelope(_env())
    assert exc_info.value.code == ENVELOPE_INVALID


def test_workbench_envelope_extra_allow() -> None:
    env = WorkbenchEnvelope.model_validate(_env(**{"x-extra": 1}))
    assert env.model_dump()["x-extra"] == 1
