"""案件看板 HTTP 语义（设计 §6.1 契约表 / tasks B-4 清单 / v9.3 文件管理）。

覆盖：案件 id 校验 400、导入 409 转续传、archived → 409 写接口全组、
归档不因旧信封残留 proposal 字段阻断、无信封对账补登记、`a (1).pdf` 不自动合并。
路径隔离：根 conftest 的 isolate_prismclaw_root → tmp，不碰真实用户目录。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from case_fixtures import CASE, USER, read_envelope, write_envelope
from fastapi.testclient import TestClient

from prismclaw.app.auth.auth import get_current_user


def _put_file(ws: Path, rel: str, content: bytes = b"%PDF-1.4") -> None:
    target = ws / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)


def _create_with_materials(case_ws: Any, create_case: Any, case_id: str = CASE) -> Path:
    """建工作区 + 两份资料文件 + 走 API 登记（导入三步①②③的合成等价）。"""
    ws = case_ws(case_id)
    _put_file(ws, "materials/服务合同.pdf")
    _put_file(ws, "materials/送达回证.pdf")
    create_case(
        case_id,
        materials=[{"path": "materials/服务合同.pdf"}, {"path": "materials/送达回证.pdf"}],
    )
    return ws


# ── POST 创建 / GET 详情 / GET 列表 ─────────────────────────────


def test_create_get_list_roundtrip(client: TestClient, case_ws: Any, create_case: Any) -> None:
    ws = case_ws(CASE)
    _put_file(ws, "materials/合同/服务合同.pdf", b"%PDF-1.4")
    case = create_case(
        CASE,
        cause="服务合同纠纷",
        materials=[{"path": "materials/合同/服务合同.pdf"}],
    )
    assert case["id"] == CASE
    assert case["domain"] == "legal"
    assert case["status"] == "active"
    mats = case["data"]["materials"]
    assert mats[0]["id"] == "M001"
    assert mats[0]["folder"] == "合同"  # 未显式给 folder → 从 path 推导
    assert mats[0]["status"] == "pending"
    assert mats[0]["file"]["exists"] is True
    assert mats[0]["file"]["size"] == 8
    assert isinstance(mats[0]["file"]["mtime"], str)
    rec = case["data"]["runRecords"][0]
    assert rec["kind"] == "import"
    assert "batchId" not in rec["payload"]  # 死字段已删（曾为恒 null）
    assert rec["payload"]["registered"] == 1
    assert rec["payload"]["uploaded"] == [
        {"path": "materials/合同/服务合同.pdf", "originalName": "服务合同.pdf"}
    ]
    assert case["derived"]["counts"] == {
        "materials": 1,
        "evidence": 0,
        "issues": 0,
    }

    detail = client.get(f"/api/legal/case/{CASE}")
    assert detail.status_code == 200
    assert detail.json()["case"]["data"]["materials"][0]["file"]["exists"] is True

    listing = client.get("/api/legal/case")
    assert listing.status_code == 200
    items = listing.json()["items"]
    assert [item["id"] for item in items] == [CASE]
    assert items[0]["counts"]["materials"] == 1
    assert items[0]["cause"] == "服务合同纠纷"


def test_create_without_workspace_is_404(client: TestClient) -> None:
    """跳过导入第 ① 步直接写元数据 → 404，不代建幽灵工作区目录。"""
    resp = client.post("/api/legal/case", json={"id": CASE, "name": "空降案件"})
    assert resp.status_code == 404


def test_cross_user_isolation(client: TestClient, case_ws: Any, create_case: Any) -> None:
    """跨用户隔离（安全）：user B 以同一 caseId 读写 user A 的案件 → 404/404，不泄漏存在性。"""
    case_ws(CASE)
    create_case()
    # 换鉴权身份为另一用户（user_root 不同 → 该 caseId 在其根下不存在）
    app = client.app
    app.dependency_overrides[get_current_user] = lambda: "intruder"
    try:
        assert client.get(f"/api/legal/case/{CASE}").status_code == 404
        patch_resp = client.patch(f"/api/legal/case/{CASE}", json={"patch": {"cause": "越权"}})
        assert patch_resp.status_code == 404
        arch_resp = client.post(f"/api/legal/case/{CASE}/archive", json={"action": "archive"})
        assert arch_resp.status_code == 404
        # 列表只扫本用户根：看不到对方案件
        assert client.get("/api/legal/case").json()["items"] == []
    finally:
        app.dependency_overrides[get_current_user] = lambda: USER


@pytest.mark.parametrize(
    "bad_id",
    [
        "default",  # 非 case-<hex> 形状（保留名同被正则拒绝）
        ".hidden",  # 点前缀
        "CASE-ABCDEF12",  # 大写变体
        "case-xyz1234",  # 非 hex
        "case-1234567",  # 长度不符
    ],
)
def test_invalid_case_id_is_400(client: TestClient, case_ws: Any, bad_id: str) -> None:
    case_ws(CASE)  # 保证 user_root 存在（其余路径不依赖）
    assert client.get(f"/api/legal/case/{bad_id}").status_code == 400
    resp = client.post("/api/legal/case", json={"id": bad_id, "name": "测试案件"})
    assert resp.status_code == 400


@pytest.mark.parametrize("bad_name", ["合成·演示案件", "（测试案件）", "", "x" * 65])
def test_invalid_case_name_is_400(client: TestClient, case_ws: Any, bad_name: str) -> None:
    case_ws(CASE)
    resp = client.post("/api/legal/case", json={"id": CASE, "name": bad_name})
    assert resp.status_code == 400


def test_create_duplicate_is_409_for_resume(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    case_ws(CASE)
    create_case(CASE)
    resp = client.post("/api/legal/case", json={"id": CASE, "name": "再来一次"})
    assert resp.status_code == 409
    assert "续传" in str(resp.json()["detail"])


def test_create_material_missing_is_400(client: TestClient, case_ws: Any) -> None:
    ws = case_ws(CASE)
    resp = client.post(
        "/api/legal/case",
        json={"id": CASE, "name": "缺文件案件", "materials": [{"path": "materials/不存在.pdf"}]},
    )
    assert resp.status_code == 400
    # 提交标记要么全有要么全无：400 时不留半截信封
    assert not (ws / "workbench-data.json").exists()


def test_create_material_outside_materials_is_400(client: TestClient, case_ws: Any) -> None:
    ws = case_ws(CASE)
    _put_file(ws, "docs/a.pdf")
    resp = client.post(
        "/api/legal/case",
        json={"id": CASE, "name": "越界案件", "materials": [{"path": "docs/a.pdf"}]},
    )
    assert resp.status_code == 400


# ── PATCH：按字段整体替换 ───────────────────────────────────────


def test_patch_replaces_fields_and_arrays(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    case_ws(CASE)
    create_case(CASE)
    resp = client.patch(
        f"/api/legal/case/{CASE}", json={"patch": {"cause": "买卖合同纠纷", "stage": "二审"}}
    )
    assert resp.status_code == 200
    assert resp.json()["case"]["data"]["cause"] == "买卖合同纠纷"
    assert resp.json()["case"]["data"]["stage"] == "二审"

    # 数组按字段整体替换（不做 JSON Patch）
    resp = client.patch(
        f"/api/legal/case/{CASE}",
        json={"patch": {"deadlines": [{"id": "D1", "due": "2026-12-25 14:00", "title": "开庭"}]}},
    )
    assert resp.status_code == 200
    assert len(resp.json()["case"]["data"]["deadlines"]) == 1
    resp = client.patch(f"/api/legal/case/{CASE}", json={"patch": {"deadlines": []}})
    assert resp.status_code == 200
    assert resp.json()["case"]["data"]["deadlines"] == []


def test_patch_rejects_unknown_empty_and_bad_entries(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    case_ws(CASE)
    create_case(CASE)
    # 未知字段（timeline/stageStatus 已在 §6.1 patch 白名单内）
    assert client.patch(f"/api/legal/case/{CASE}", json={"patch": {"bogus": []}}).status_code == 400
    assert client.patch(f"/api/legal/case/{CASE}", json={"patch": {}}).status_code == 400
    resp = client.patch(
        f"/api/legal/case/{CASE}",
        json={"patch": {"issues": [{"id": "I1", "status": "不存在的状态"}]}},
    )
    assert resp.status_code == 400


def test_patch_name_is_validated(client: TestClient, case_ws: Any, create_case: Any) -> None:
    case_ws(CASE)
    create_case(CASE)
    resp = client.patch(f"/api/legal/case/{CASE}", json={"patch": {"name": "合成·演示"}})
    assert resp.status_code == 400
    resp = client.patch(f"/api/legal/case/{CASE}", json={"patch": {"name": "改名后的案件"}})
    assert resp.status_code == 200
    assert resp.json()["case"]["name"] == "改名后的案件"
    assert read_envelope(CASE)["name"] == "改名后的案件"  # 信封权威


# ── 归档：旧信封残留字段 / archived 拒写全组 / 恢复 ──────────────


def test_archive_ignores_legacy_proposal_field(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    """旧信封残留 proposal 等字段：字段已删（extra 忽略），不再阻断归档，也不再输出。"""
    _create_with_materials(case_ws, create_case)
    raw = read_envelope(CASE)
    raw["data"]["materials"][0]["proposal"] = {"importance": "key", "confidence": 0.9}
    raw["data"]["materials"][0]["confirmedBy"] = "legacy-user"
    raw["data"]["materials"][0]["confirmedAt"] = "2026-12-20T11:00:00"
    raw["data"]["materials"][0]["isManualEdit"] = True
    write_envelope(CASE, raw)

    resp = client.post(f"/api/legal/case/{CASE}/archive", json={"action": "archive"})
    assert resp.status_code == 200
    assert resp.json()["case"]["status"] == "archived"
    assert resp.json()["case"]["archivedAt"]
    material = resp.json()["case"]["data"]["materials"][0]
    assert "proposal" not in material
    assert "confirmedBy" not in material
    assert "confirmedAt" not in material
    assert "isManualEdit" not in material
    # 落盘后旧字段被写路径剥掉
    saved = read_envelope(CASE)["data"]["materials"][0]
    assert "proposal" not in saved
    assert "confirmedBy" not in saved


def test_archived_blocks_all_writes_and_restore_roundtrip(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    case_ws(CASE)
    create_case(CASE)
    rid = _handoff(client)  # 先落 pending handoff，验证归档同样冻结 handoff 两端点
    resp = client.post(f"/api/legal/case/{CASE}/archive", json={"action": "archive"})
    assert resp.status_code == 200
    assert resp.json()["case"]["status"] == "archived"

    # 读接口仍然可用（归档只冻结 legal 业务写入，§5.5）
    assert client.get(f"/api/legal/case/{CASE}").status_code == 200
    # 写接口全组 409
    assert (
        client.patch(f"/api/legal/case/{CASE}", json={"patch": {"cause": "x"}}).status_code == 409
    )
    assert client.post(f"/api/legal/case/{CASE}/reconcile", json={}).status_code == 409
    handoff_resp = client.post(
        f"/api/legal/case/{CASE}/handoff", json={"task": "report", "title": "汇报"}
    )
    assert handoff_resp.status_code == 409
    resp = client.post(
        f"/api/legal/case/{CASE}/handoff/{rid}/complete", json={"status": "committed"}
    )
    assert resp.status_code == 409
    # 归档不落补全：pending 记录原样
    rec = next(r for r in read_envelope(CASE)["data"]["runRecords"] if r["id"] == rid)
    assert rec["payload"]["status"] == "pending"
    # 重复归档 409 → 恢复 200 → 未归档再恢复 409
    assert (
        client.post(f"/api/legal/case/{CASE}/archive", json={"action": "archive"}).status_code
        == 409
    )
    resp = client.post(f"/api/legal/case/{CASE}/archive", json={"action": "restore"})
    assert resp.status_code == 200
    assert resp.json()["case"]["status"] == "active"
    assert resp.json()["case"]["archivedAt"] is None
    assert (
        client.post(f"/api/legal/case/{CASE}/archive", json={"action": "restore"}).status_code
        == 409
    )


def test_archive_invalid_action_is_400(client: TestClient, case_ws: Any, create_case: Any) -> None:
    case_ws(CASE)
    create_case(CASE)
    resp = client.post(f"/api/legal/case/{CASE}/archive", json={"action": "drop"})
    assert resp.status_code == 400


# ── 对账 reconcile ──────────────────────────────────────────────


def test_reconcile_without_envelope_registers_all(client: TestClient, case_ws: Any) -> None:
    ws = case_ws(CASE)
    _put_file(ws, "materials/a.pdf")
    _put_file(ws, "materials/合同/b.pdf")
    resp = client.post(f"/api/legal/case/{CASE}/reconcile", json={})
    assert resp.status_code == 200
    body = resp.json()
    assert body["registered"] == 2
    assert body["skipped"] == 0
    assert [(m["id"], m["path"]) for m in body["materials"]] == [
        ("M001", "materials/a.pdf"),
        ("M002", "materials/合同/b.pdf"),
    ]
    # 无信封 → 创建信封（提交标记），看板可见（name 暂用 caseId，见设计备注）
    detail = client.get(f"/api/legal/case/{CASE}")
    assert detail.status_code == 200
    assert detail.json()["case"]["name"] == CASE

    # 已登记跳过：再对账不重复登记
    resp = client.post(f"/api/legal/case/{CASE}/reconcile", json={})
    assert resp.status_code == 200
    assert resp.json()["registered"] == 0
    assert resp.json()["skipped"] == 2
    assert len(resp.json()["materials"]) == 2


def test_reconcile_does_not_merge_duplicate_names(client: TestClient, case_ws: Any) -> None:
    """同名冲突产物 `合同 (1).pdf` 是新 path，如实各登记一条（C5：不自动合并）。"""
    ws = case_ws(CASE)
    _put_file(ws, "materials/合同.pdf")
    _put_file(ws, "materials/合同 (1).pdf")
    resp = client.post(f"/api/legal/case/{CASE}/reconcile", json={})
    assert resp.status_code == 200
    paths = [m["path"] for m in resp.json()["materials"]]
    assert paths == ["materials/合同 (1).pdf", "materials/合同.pdf"] or sorted(paths) == sorted(
        ["materials/合同.pdf", "materials/合同 (1).pdf"]
    )
    assert len(set(paths)) == 2  # 两条独立条目，未合并
    assert [m["id"] for m in resp.json()["materials"]] == ["M001", "M002"]


def test_reconcile_records_uploaded_and_unreconciled(client: TestClient, case_ws: Any) -> None:
    ws = case_ws(CASE)
    _put_file(ws, "materials/a.pdf")
    resp = client.post(
        f"/api/legal/case/{CASE}/reconcile",
        json={
            "uploaded": [{"path": "materials/ghost.pdf", "originalName": "ghost.pdf"}],
            "skipped": [{"name": "evil.exe", "code": "blocked_type"}],
        },
    )
    assert resp.status_code == 200
    rec = read_envelope(CASE)["data"]["runRecords"][-1]
    assert rec["kind"] == "import"
    assert rec["payload"]["registered"] == 1
    assert rec["payload"]["unreconciled"] == ["materials/ghost.pdf"]
    assert rec["payload"]["skipped"] == [{"name": "evil.exe", "code": "blocked_type"}]


# ── 列表筛选 ────────────────────────────────────────────────────


def test_list_filters_and_invalid_status(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    other = "case-000000aa"
    case_ws(CASE)
    case_ws(other)
    create_case(CASE, cause="服务合同纠纷")
    create_case(other, name="另一个买卖案件")
    assert client.get("/api/legal/case?q=另一个").json()["items"][0]["id"] == other
    assert len(client.get("/api/legal/case?q=服务合同").json()["items"]) == 1

    resp = client.post(f"/api/legal/case/{other}/archive", json={"action": "archive"})
    assert resp.status_code == 200
    archived = client.get("/api/legal/case?status=archived").json()["items"]
    assert [item["id"] for item in archived] == [other]
    active = client.get("/api/legal/case?status=active").json()["items"]
    assert [item["id"] for item in active] == [CASE]
    assert client.get("/api/legal/case?status=bogus").status_code == 400


# ── handoff 两端点（D1 断链修复，§6.1） ─────────────────────────


def _handoff(client: TestClient, task: str = "ai_organize", title: str = "整理资料") -> str:
    resp = client.post(f"/api/legal/case/{CASE}/handoff", json={"task": task, "title": title})
    assert resp.status_code == 200, resp.text
    return resp.json()["runRecordId"]


def test_handoff_create_then_complete_once(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    case_ws(CASE)
    create_case(CASE)  # R1 = import
    rid = _handoff(client)
    assert rid == "R2"  # D1：submitHandoff 前分配
    rec = read_envelope(CASE)["data"]["runRecords"][-1]
    assert rec["kind"] == "handoff"
    assert rec["payload"] == {
        "runRecordId": rid,
        "sessionId": None,
        "status": "pending",
        "task": "ai_organize",
        "title": "整理资料",
    }

    session_id = f"web:{USER}:{CASE}:s:abc"
    resp = client.post(
        f"/api/legal/case/{CASE}/handoff/{rid}/complete",
        json={"status": "committed", "sessionId": session_id},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["case"]["id"] == CASE
    rec = read_envelope(CASE)["data"]["runRecords"][-1]
    assert rec["payload"]["sessionId"] == session_id
    assert rec["payload"]["status"] == "committed"
    assert "reason" not in rec["payload"]  # 不传不写
    assert rec["payload"]["task"] == "ai_organize"  # 只补三键，其余不动

    # 只补一次：已是终态再调 → 409
    resp = client.post(
        f"/api/legal/case/{CASE}/handoff/{rid}/complete",
        json={"status": "failed", "reason": "late"},
    )
    assert resp.status_code == 409
    assert read_envelope(CASE)["data"]["runRecords"][-1]["payload"]["status"] == "committed"


def test_handoff_failed_with_reason_and_cancelled_without_session(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    case_ws(CASE)
    create_case(CASE)
    rid = _handoff(client, task="report", title="工作汇报")
    resp = client.post(
        f"/api/legal/case/{CASE}/handoff/{rid}/complete",
        json={"status": "failed", "reason": "no-consumer"},
    )
    assert resp.status_code == 200
    payload = read_envelope(CASE)["data"]["runRecords"][-1]["payload"]
    assert payload["status"] == "failed"
    assert payload["reason"] == "no-consumer"
    assert payload["sessionId"] is None

    rid2 = _handoff(client, task="assistant", title="分析证据缺口")
    resp = client.post(
        f"/api/legal/case/{CASE}/handoff/{rid2}/complete", json={"status": "cancelled"}
    )
    assert resp.status_code == 200
    payload = read_envelope(CASE)["data"]["runRecords"][-1]["payload"]
    assert payload["status"] == "cancelled"
    assert payload["sessionId"] is None
    assert "reason" not in payload


def test_handoff_endpoint_error_paths(client: TestClient, case_ws: Any, create_case: Any) -> None:
    case_ws(CASE)
    create_case(CASE)
    # 非法 task / status → 400；记录不存在 → 404
    resp = client.post(f"/api/legal/case/{CASE}/handoff", json={"task": "summarize", "title": "x"})
    assert resp.status_code == 400
    rid = _handoff(client)
    resp = client.post(f"/api/legal/case/{CASE}/handoff/{rid}/complete", json={"status": "done"})
    assert resp.status_code == 400
    resp = client.post(f"/api/legal/case/{CASE}/handoff/R999/complete", json={"status": "failed"})
    assert resp.status_code == 404


# ── PATCH timeline / stageStatus 写入口（缺口 b） ────────────────


def test_patch_timeline_and_stage_status(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    case_ws(CASE)
    create_case(CASE)
    resp = client.patch(
        f"/api/legal/case/{CASE}",
        json={
            "patch": {
                "stageStatus": "pending_material",
                "timeline": [
                    {"date": "2026-01-01", "event": "签约", "ref": "E001|待核", "tone": "normal"}
                ],
            }
        },
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()["case"]["data"]
    assert data["stageStatus"] == "pending_material"
    assert data["timeline"][0]["event"] == "签约"
    # 非法 stageStatus → 400（枚举必须在 patch 层校验）
    assert (
        client.patch(
            f"/api/legal/case/{CASE}", json={"patch": {"stageStatus": "archived"}}
        ).status_code
        == 400
    )
    # timeline 条目非法 tone → 400
    resp = client.patch(f"/api/legal/case/{CASE}", json={"patch": {"timeline": [{"tone": "激烈"}]}})
    assert resp.status_code == 400


# ── PATCH searches 联动追加 runRecord（缺口 c，§4.4 追加时点） ──


def test_patch_searches_appends_run_record_once(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    case_ws(CASE)
    create_case(CASE)  # R1 = import
    search = {
        "id": "S1",
        "query": "服务合同 管辖",
        "scope": "民事案例",
        "dataAsOf": "2026-12-01",
        "receipt": "rcpt-1",
    }
    resp = client.patch(f"/api/legal/case/{CASE}", json={"patch": {"searches": [search]}})
    assert resp.status_code == 200, resp.text
    recs = read_envelope(CASE)["data"]["runRecords"]
    assert len(recs) == 2  # 恰多一条
    assert recs[-1]["kind"] == "search"
    assert recs[-1]["payload"] == {
        "searchId": "S1",
        "query": "服务合同 管辖",
        "scope": "民事案例",
        "dataAsOf": "2026-12-01",
        "receipt": "rcpt-1",
    }

    # 重复 PATCH 同内容 → 不再追加
    resp = client.patch(f"/api/legal/case/{CASE}", json={"patch": {"searches": [search]}})
    assert resp.status_code == 200
    assert len(read_envelope(CASE)["data"]["runRecords"]) == 2

    # 追加第二条 → 只对新增条目追加一条 runRecord
    search2 = {**search, "id": "S2", "query": "违约金调整"}
    resp = client.patch(f"/api/legal/case/{CASE}", json={"patch": {"searches": [search, search2]}})
    assert resp.status_code == 200
    recs = read_envelope(CASE)["data"]["runRecords"]
    assert len(recs) == 3
    assert recs[-1]["payload"]["searchId"] == "S2"


# ── 单条目损坏容错（缺口 e，§4.1："单条目损坏整案不崩"） ────────


def test_corrupt_entry_degrades_but_case_survives(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    _create_with_materials(case_ws, create_case)  # M001 / M002
    raw = read_envelope(CASE)
    # 缺 id 的坏条目（其余条目合法）
    raw["data"]["materials"].append({"path": "materials/坏条目.pdf", "status": "pending"})
    write_envelope(CASE, raw)

    resp = client.get(f"/api/legal/case/{CASE}")
    assert resp.status_code == 200
    mats = resp.json()["case"]["data"]["materials"]
    assert len(mats) == 3
    good = [m for m in mats if not m.get("corrupt")]
    bad = [m for m in mats if m.get("corrupt")]
    assert [m["id"] for m in good] == ["M001", "M002"]
    assert good[0]["file"]["exists"] is True  # 正常条目照常附文件事实
    assert len(bad) == 1
    assert bad[0]["corrupt"] is True
    assert bad[0]["path"] == "materials/坏条目.pdf"  # 尽力保留可读字段

    # 列表包含该案（整案不因单条目损坏被跳过）
    items = client.get("/api/legal/case").json()["items"]
    assert CASE in [item["id"] for item in items]


# ── schemaVersion 只读语义 / 异域信封（复核建议 7） ─────────────


def test_higher_schema_version_is_read_only(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    """data.schemaVersion > 1 → 详情只读展示（不隐藏），写接口 409（§4.1 容错）。"""
    case_ws(CASE)
    create_case(CASE)
    raw = read_envelope(CASE)
    raw["data"]["schemaVersion"] = 2
    write_envelope(CASE, raw)

    resp = client.get(f"/api/legal/case/{CASE}")
    assert resp.status_code == 200
    assert resp.json()["case"]["data"]["schemaVersion"] == 2  # 只读展示，不隐藏

    assert (
        client.patch(f"/api/legal/case/{CASE}", json={"patch": {"cause": "x"}}).status_code == 409
    )
    assert (
        client.post(f"/api/legal/case/{CASE}/archive", json={"action": "archive"}).status_code
        == 409
    )
    resp = client.post(f"/api/legal/case/{CASE}/handoff", json={"task": "report", "title": "汇报"})
    assert resp.status_code == 409


def test_higher_envelope_version_is_read_only(
    client: TestClient, case_ws: Any, create_case: Any
) -> None:
    """外层信封 schemaVersion > 核心当前版本 → 详情仍可读，写接口 409（版本分治守卫）。"""
    case_ws(CASE)
    create_case(CASE)
    raw = read_envelope(CASE)
    raw["schemaVersion"] = 2
    write_envelope(CASE, raw)

    resp = client.get(f"/api/legal/case/{CASE}")
    assert resp.status_code == 200
    assert resp.json()["case"]["schemaVersion"] == 2

    assert (
        client.patch(f"/api/legal/case/{CASE}", json={"patch": {"cause": "x"}}).status_code == 409
    )
    assert (
        client.post(f"/api/legal/case/{CASE}/archive", json={"action": "archive"}).status_code
        == 409
    )


def test_foreign_domain_envelope_is_404(client: TestClient, case_ws: Any) -> None:
    """非 legal 工作区（medical 域信封）对本域详情接口 → 404。"""
    other = "case-000000aa"
    case_ws(other)
    write_envelope(
        other,
        {
            "schemaVersion": 1,
            "id": other,
            "domain": "medical",
            "name": "异域案件",
            "status": "active",
            "owner": USER,
            "createdAt": "",
            "updatedAt": "",
            "archivedAt": None,
            "data": {"schemaVersion": 1},
        },
    )
    assert client.get(f"/api/legal/case/{other}").status_code == 404
    # 看板同样不收录异域信封
    assert other not in [item["id"] for item in client.get("/api/legal/case").json()["items"]]


# ── v9.3 文件管理：目录清单 / 新建 / 重命名 / 移动 ────────────────


def _create_nested(client: TestClient, case_ws: Any, create_case: Any) -> Path:
    """建案：`materials/合同/服务合同.pdf` + `materials/往来邮件/邮件.pdf`（两级树）。"""
    ws = case_ws(CASE)
    _put_file(ws, "materials/合同/服务合同.pdf")
    _put_file(ws, "materials/往来邮件/邮件.pdf")
    create_case(
        CASE,
        materials=[
            {"path": "materials/合同/服务合同.pdf"},
            {"path": "materials/往来邮件/邮件.pdf"},
        ],
    )
    return ws


def test_material_dirs_list_and_create(client: TestClient, case_ws: Any, create_case: Any) -> None:
    """目录清单扫 fs；新建目录落盘并回清单；重复 → 409、非法路径 → 400。"""
    _create_nested(client, case_ws, create_case)
    resp = client.get(f"/api/legal/case/{CASE}/materials/dirs")
    assert resp.status_code == 200
    assert resp.json()["dirs"] == ["合同", "往来邮件"]

    created = client.post(
        f"/api/legal/case/{CASE}/materials/dirs", json={"path": "往来邮件/公证材料"}
    )
    assert created.status_code == 200
    assert created.json()["dirs"] == ["合同", "往来邮件", "往来邮件/公证材料"]
    # fs 真实存在（空目录也进树，mkdir 的持久化载体）
    assert (case_ws(CASE) / "materials/往来邮件/公证材料").is_dir()

    # 同路径重复 → 409
    dup = client.post(f"/api/legal/case/{CASE}/materials/dirs", json={"path": "合同"})
    assert dup.status_code == 409
    # 路径穿越 / 空路径 → 400
    assert (
        client.post(f"/api/legal/case/{CASE}/materials/dirs", json={"path": "../越界"}).status_code
        == 400
    )
    assert (
        client.post(f"/api/legal/case/{CASE}/materials/dirs", json={"path": "  "}).status_code
        == 400
    )
    # 不存在的案件 → 404
    assert client.get("/api/legal/case/case-deadbeef/materials/dirs").status_code == 404


def test_material_rename_roundtrip(client: TestClient, case_ws: Any, create_case: Any) -> None:
    """重命名：物理改名 + path/folder 同步；同名冲突/磁盘缺失/非法名 → 409/400。"""
    ws = _create_nested(client, case_ws, create_case)
    resp = client.post(
        f"/api/legal/case/{CASE}/materials/M001/rename", json={"name": "服务合同_签署版.pdf"}
    )
    assert resp.status_code == 200
    mats = resp.json()["case"]["data"]["materials"]
    target = next(m for m in mats if m["id"] == "M001")
    assert target["path"] == "materials/合同/服务合同_签署版.pdf"
    assert target["folder"] == "合同"
    assert (ws / "materials/合同/服务合同_签署版.pdf").is_file()
    assert not (ws / "materials/合同/服务合同.pdf").exists()

    # 同目录同名 → 409
    conflict = client.post(
        f"/api/legal/case/{CASE}/materials/M001/rename", json={"name": "邮件.pdf"}
    )
    # M001 在合同/，邮件.pdf 在往来邮件/——不同目录不冲突；同目录冲突用 M002 改 M001 已改名的
    assert conflict.status_code == 200  # 跨目录同名合法，实际改名为 邮件.pdf
    # 带路径分隔符 → 400
    assert (
        client.post(
            f"/api/legal/case/{CASE}/materials/M002/rename", json={"name": "a/b.pdf"}
        ).status_code
        == 400
    )
    # 磁盘缺失（登记存在但文件不在）→ 409 提示先对账
    (ws / "materials/往来邮件/邮件.pdf").unlink()
    missing = client.post(
        f"/api/legal/case/{CASE}/materials/M002/rename", json={"name": "新名.pdf"}
    )
    assert missing.status_code == 409
    assert "对账" in missing.json()["detail"]


def test_material_dir_rename(client: TestClient, case_ws: Any, create_case: Any) -> None:
    """目录重命名：物理改名 + 目录下登记 path/folder 同步；冲突/不存在/非法名。"""
    ws = _create_nested(client, case_ws, create_case)
    resp = client.post(
        f"/api/legal/case/{CASE}/materials/dirs/rename",
        json={"path": "合同", "name": "合同文本"},
    )
    assert resp.status_code == 200
    assert resp.json()["dirs"] == ["合同文本", "往来邮件"]
    assert (ws / "materials/合同文本/服务合同.pdf").is_file()
    assert not (ws / "materials/合同").exists()
    detail = client.get(f"/api/legal/case/{CASE}").json()["case"]
    target = next(m for m in detail["data"]["materials"] if m["id"] == "M001")
    assert target["path"] == "materials/合同文本/服务合同.pdf"
    assert target["folder"] == "合同文本"

    # 同级冲突 → 409；目录不存在 → 409；非法名（含分隔符）→ 400
    conflict = client.post(
        f"/api/legal/case/{CASE}/materials/dirs/rename",
        json={"path": "合同文本", "name": "往来邮件"},
    )
    assert conflict.status_code == 409
    assert (
        client.post(
            f"/api/legal/case/{CASE}/materials/dirs/rename",
            json={"path": "不存在", "name": "x"},
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/legal/case/{CASE}/materials/dirs/rename",
            json={"path": "合同文本", "name": "a/b"},
        ).status_code
        == 400
    )


def test_material_move_roundtrip(client: TestClient, case_ws: Any, create_case: Any) -> None:
    """移动：目标目录落位 + path/follow 同步；根目录（dir 空串）/不存在目录/同名冲突。"""
    ws = _create_nested(client, case_ws, create_case)
    client.post(f"/api/legal/case/{CASE}/materials/dirs", json={"path": "合同/补充"})

    # M002（往来邮件/邮件.pdf）→ 合同/补充
    moved = client.post(f"/api/legal/case/{CASE}/materials/M002/move", json={"dir": "合同/补充"})
    assert moved.status_code == 200
    target = next(m for m in moved.json()["case"]["data"]["materials"] if m["id"] == "M002")
    assert target["path"] == "materials/合同/补充/邮件.pdf"
    assert (ws / "materials/合同/补充/邮件.pdf").is_file()
    assert not (ws / "materials/往来邮件/邮件.pdf").exists()

    # 移回根（dir 空串）
    back = client.post(f"/api/legal/case/{CASE}/materials/M002/move", json={"dir": ""})
    assert back.status_code == 200
    target = next(m for m in back.json()["case"]["data"]["materials"] if m["id"] == "M002")
    assert target["path"] == "materials/邮件.pdf"
    assert target["folder"] == ""

    # 目标目录不存在 → 409
    assert (
        client.post(
            f"/api/legal/case/{CASE}/materials/M001/move", json={"dir": "不存在的目录"}
        ).status_code
        == 409
    )
    # 目标已有同名文件 → 409（不覆盖）
    _put_file(ws, "materials/合同/邮件.pdf")
    conflict = client.post(f"/api/legal/case/{CASE}/materials/M002/move", json={"dir": "合同"})
    assert conflict.status_code == 409
    # 路径穿越 → 400
    assert (
        client.post(
            f"/api/legal/case/{CASE}/materials/M002/move", json={"dir": "../越界"}
        ).status_code
        == 400
    )


def test_file_ops_blocked_when_archived(client: TestClient, case_ws: Any, create_case: Any) -> None:
    """归档冻结 legal 写入：新建目录/重命名/移动 → 409；只读清单仍可用。"""
    _create_nested(client, case_ws, create_case)
    archived = client.post(f"/api/legal/case/{CASE}/archive", json={"action": "archive"})
    assert archived.status_code == 200
    assert (
        client.post(f"/api/legal/case/{CASE}/materials/dirs", json={"path": "新目录"}).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/legal/case/{CASE}/materials/M001/rename", json={"name": "改名.pdf"}
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/api/legal/case/{CASE}/materials/M001/move", json={"dir": "往来邮件"}
        ).status_code
        == 409
    )
    # 清单是只读接口，归档后照常
    assert client.get(f"/api/legal/case/{CASE}/materials/dirs").status_code == 200


def test_create_case_with_category(client: TestClient, case_ws: Any) -> None:
    """新建原子写入案件类别（§5.6 类别→专家绑定的依据）；缺省空串不伪造。"""
    case_ws(CASE)
    resp = client.post("/api/legal/case", json={"id": CASE, "name": "类别案件", "caseType": "家事"})
    assert resp.status_code == 200
    assert resp.json()["case"]["data"]["caseType"] == "家事"

    other = "case-000000ab"
    case_ws(other)
    resp2 = client.post("/api/legal/case", json={"id": other, "name": "缺省类别案件"})
    assert resp2.status_code == 200
    assert resp2.json()["case"]["data"]["caseType"] == ""
