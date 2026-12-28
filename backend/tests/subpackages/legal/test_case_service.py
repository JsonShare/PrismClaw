"""services/case_service.py：原子写 + 并发写锁、编号分配、列表扫描、handoff 记录。

HTTP 语义在 test_case_api；本文件直调服务层，专注事务与扫描行为。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from case_fixtures import CASE, USER, read_envelope

from prismclaw.infra.workspace_paths import resolve_user_root
from subpackages.legal.domain.case import CreateCaseInput, ReconcileInput
from subpackages.legal.services import case_service as svc
from subpackages.legal.services.case_service import CaseNotFound, CaseValidationError


@pytest.fixture(autouse=True)
def _case_dir(case_ws: Callable[[str], Path]) -> None:
    """默认用例都从「工作区已存在（导入第 ① 步完成）」起步。"""
    case_ws(CASE)


def _create(case_id: str = CASE, **overrides: Any) -> dict[str, Any]:
    """建一个空案件（_case_dir 已建好工作区目录）。"""
    return svc.create_case(USER, CreateCaseInput(id=case_id, name="服务合同纠纷案件", **overrides))


# ── 原子写 + 工作区写锁（核心 workbench_write_lock） ─────────────


def test_concurrent_patches_do_not_lose_fields(case_ws: Path) -> None:
    """两个线程各改各的字段（各 30 轮），锁覆盖 load→modify→save，字段不丢。"""
    _create()
    ws = case_ws(CASE)

    def _patch_loop(fields: dict[str, str]) -> None:
        for _ in range(30):
            svc.patch_case(USER, CASE, fields)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(_patch_loop, {"cause": "服务合同纠纷"}),
            pool.submit(_patch_loop, {"stage": "二审"}),
            pool.submit(_patch_loop, {"partyRole": "原告"}),
            pool.submit(_patch_loop, {"client": "合成委托人 A"}),
        ]
        for fut in futures:
            fut.result()

    detail = svc.get_case(USER, CASE)
    data = detail["data"]
    assert data["cause"] == "服务合同纠纷"
    assert data["stage"] == "二审"
    assert data["partyRole"] == "原告"
    assert data["client"] == "合成委托人 A"
    # 落盘文件始终是完整 JSON，且原子写的临时文件不残留
    raw = json.loads((ws / "workbench-data.json").read_text(encoding="utf-8"))
    assert raw["id"] == CASE
    assert not list(ws.glob(".workbench.*.tmp"))


def test_save_is_atomic_replace_leaves_no_partial(case_ws: Path) -> None:
    _create()
    svc.patch_case(USER, CASE, {"cause": "买卖合同"})
    ws = case_ws(CASE)
    assert sorted(p.name for p in ws.iterdir()) == ["workbench-data.json"]


# ── 编号分配（M/E/I/D/S/R 单调递增，写锁内） ────────────────────


def test_numbering_across_create_reconcile_and_records(case_ws: Path) -> None:
    ws = case_ws(CASE)
    (ws / "materials").mkdir()
    (ws / "materials" / "a.pdf").write_bytes(b"%PDF-1")
    _create(
        CASE,
        materials=[{"path": "materials/a.pdf"}],
    )
    env = read_envelope(CASE)
    assert [m["id"] for m in env["data"]["materials"]] == ["M001"]
    assert [r["id"] for r in env["data"]["runRecords"]] == ["R1"]

    # 对账补登记第二个文件 → M002；import 记录 → R2
    (ws / "materials" / "b.pdf").write_bytes(b"%PDF-2")
    result = svc.reconcile_case(USER, CASE, ReconcileInput())
    assert result["registered"] == 1
    env = read_envelope(CASE)
    assert [m["id"] for m in env["data"]["materials"]] == ["M001", "M002"]
    assert [r["id"] for r in env["data"]["runRecords"]] == ["R1", "R2"]

    # handoff → R3（D1：submitHandoff 前分配）
    rid = svc.record_handoff(USER, CASE, "ai_organize", "整理资料")
    assert rid == "R3"


# ── handoff 记录（D1：pending → onComplete 补全） ────────────────


def test_record_and_complete_handoff_only_fill_two_fields() -> None:
    _create()
    rid = svc.record_handoff(USER, CASE, "ai_organize", "整理资料")
    env = read_envelope(CASE)
    rec = env["data"]["runRecords"][-1]
    assert rec["id"] == rid
    assert rec["kind"] == "handoff"
    assert rec["payload"] == {
        "runRecordId": rid,
        "sessionId": None,
        "status": "pending",
        "task": "ai_organize",
        "title": "整理资料",
    }

    svc.complete_handoff(USER, CASE, rid, "web:tester:case-3f9a2c1b:s:abc", "committed")
    rec = read_envelope(CASE)["data"]["runRecords"][-1]
    # 唯一允许的补全：sessionId + status，其余字段原样
    assert rec["payload"]["sessionId"] == "web:tester:case-3f9a2c1b:s:abc"
    assert rec["payload"]["status"] == "committed"
    assert rec["payload"]["task"] == "ai_organize"
    assert rec["payload"]["title"] == "整理资料"


def test_handoff_validation_errors() -> None:
    _create()
    with pytest.raises(CaseValidationError, match="task"):
        svc.record_handoff(USER, CASE, "summarize", "标题")
    rid = svc.record_handoff(USER, CASE, "evidence_list", "证据清单")
    with pytest.raises(CaseValidationError, match="status"):
        svc.complete_handoff(USER, CASE, rid, None, "done")
    with pytest.raises(CaseNotFound):
        svc.complete_handoff(USER, CASE, "R999", None, "failed")


# ── 列表扫描（只认 legal + 跳过保留名/点目录/非法 id/损坏） ──────


def test_list_cases_skips_reserved_dot_invalid_corrupt_foreign() -> None:
    root = resolve_user_root(USER)
    _create()  # 唯一合法案件

    def _write_env(dir_name: str, payload: dict) -> None:
        target = root / dir_name
        target.mkdir(parents=True, exist_ok=True)
        (target / "workbench-data.json").write_text(
            json.dumps(payload, ensure_ascii=False), encoding="utf-8"
        )

    legal_env = {
        "schemaVersion": 1,
        "id": "",
        "domain": "legal",
        "name": "占位",
        "status": "active",
        "owner": USER,
        "createdAt": "",
        "updatedAt": "",
        "archivedAt": None,
        "data": {"schemaVersion": 1},
    }
    # 保留名目录（内含合法 legal 信封也必须跳过）
    reserved = dict(legal_env, id="default")
    _write_env("default", reserved)
    # 点前缀目录
    _write_env(".trash", dict(legal_env, id=".trash"))
    # 非法 id（非 hex）
    _write_env("case-gggggggg", dict(legal_env, id="case-gggggggg"))
    # 损坏 JSON
    bad = root / "case-aaaaaaaa"
    bad.mkdir(parents=True, exist_ok=True)
    (bad / "workbench-data.json").write_text("{broken", encoding="utf-8")
    # 异域信封（domain != legal）
    _write_env("case-bbbbbbbb", dict(legal_env, id="case-bbbbbbbb", domain="medical"))

    items = svc.list_cases(USER, None, None)
    assert [item["id"] for item in items] == [CASE]


def test_list_cases_filters_status_and_q() -> None:
    _create()
    assert len(svc.list_cases(USER, "active", None)) == 1
    assert svc.list_cases(USER, "archived", None) == []
    assert len(svc.list_cases(USER, None, "服务合同")) == 1
    assert svc.list_cases(USER, None, "不存在的案件") == []


# ── 读路径异常 ──────────────────────────────────────────────────


def test_get_missing_case_raises_not_found() -> None:
    with pytest.raises(CaseNotFound):
        svc.get_case(USER, "case-00000001")


def test_corrupt_envelope_raises_not_found(case_ws: Path) -> None:
    ws = case_ws("case-00000002")
    (ws / "workbench-data.json").write_text("{}", encoding="utf-8")
    # 空对象过不了核心信封契约（缺 id 等必填字段）：统一收敛为 CaseNotFound，
    # 具体文案随校验阶段（信封契约 / legal 强类型 / 不可读）而定，这里只断言域异常类型。
    with pytest.raises(CaseNotFound, match="案件元数据"):
        svc.get_case(USER, "case-00000002")
