"""domain/case.py 纯规则：案件 id/名校验、编号分配、派生、PATCH 白名单。

全部无 IO——服务与 HTTP 层的语义分别在 test_case_service / test_case_api。
"""

from __future__ import annotations

import pytest

from subpackages.legal.domain.case import (
    CaseData,
    CaseValidationError,
    EvidencePoint,
    Issue,
    Material,
    case_counts,
    next_sequence_id,
    validate_case_id,
    validate_case_name,
    validate_patch,
    validate_run_record_id,
)

# ── 案件 id（域正则是核心工作区 id 规则的严格子集，保留名天然被拒） ──


@pytest.mark.parametrize(
    "bad",
    [
        "default",  # 非 case-<hex> 形状（保留名同被正则拒绝）
        ".work",  # 点前缀 + 非案件形状
        "sessions",
        ".hidden",  # 点前缀
        "CASE-ABCDEF12",  # 大写变体（大小写不敏感文件系统上必须拒绝而非放行）
        "case-ABCDEF12",
        "case-xyz1234",  # 非 hex
        "case-1234567",  # 少一位
        "case-123456789",  # 多一位
        "case-1234567g",
        "case-",
        "abc",
        "",
    ],
)
def test_validate_case_id_rejects(bad: str) -> None:
    with pytest.raises(CaseValidationError):
        validate_case_id(bad)


@pytest.mark.parametrize("good", ["case-3f9a2c1b", "case-00000000", "case-deadbeef"])
def test_validate_case_id_accepts(good: str) -> None:
    assert validate_case_id(good) == good


def test_validate_run_record_id() -> None:
    assert validate_run_record_id("R12") == "R12"
    with pytest.raises(CaseValidationError):
        validate_run_record_id("r1")
    with pytest.raises(CaseValidationError):
        validate_run_record_id("R1x")


# ── 案件名（与核心 _clean_workspace_name 同规则，C1） ────────────


def test_validate_case_name_accepts_core_rule() -> None:
    assert validate_case_name(" 合成演示案件服务合同纠纷 ") == "合成演示案件服务合同纠纷"


@pytest.mark.parametrize(
    "bad",
    [
        "合成·演示案件",  # 原型里的间隔号，核心 PATCH 会 400
        "（测试案件）",  # 全角括号
        "案,件",
        "",  # 空
        "x" * 65,  # >64
    ],
)
def test_validate_case_name_rejects(bad: str) -> None:
    with pytest.raises(CaseValidationError):
        validate_case_name(bad)


# ── 编号分配（单调递增不复用） ───────────────────────────────────


def test_next_sequence_id_m_width3() -> None:
    assert next_sequence_id([], "M", 3) == "M001"
    # 读现有最大值 +1，空洞不回填、删除不复用
    assert next_sequence_id(["M001", "M003"], "M", 3) == "M004"


def test_next_sequence_id_ignores_junk() -> None:
    assert next_sequence_id(["M001", "junk", "", "M9"], "M", 3) == "M010"
    assert next_sequence_id(["I1", "I2", "R9"], "I", 0) == "I3"
    assert next_sequence_id(["R9", "R10"], "R", 0) == "R11"


# ── 派生：counts ────────────────────────────────────────────────


def test_case_counts() -> None:
    data = CaseData(
        materials=[
            Material(id="M001", path="materials/服务合同.pdf"),
            Material(id="M002", path="materials/b.pdf"),
        ],
        evidencePoints=[EvidencePoint(id="E001", kind="FACT")],
        issues=[],
    )
    assert case_counts(data) == {"materials": 2, "evidence": 1, "issues": 0}


# ── PATCH 字段白名单 ────────────────────────────────────────────


def test_validate_patch_rejects_unknown_and_bad_shapes() -> None:
    with pytest.raises(CaseValidationError, match="未知 patch 字段"):
        validate_patch({"bogus": []})  # 未知字段（timeline/stageStatus 已入白名单）
    with pytest.raises(CaseValidationError, match="为空"):
        validate_patch({})
    with pytest.raises(CaseValidationError, match="须为字符串"):
        validate_patch({"cause": 42})
    with pytest.raises(CaseValidationError, match="须为数组"):
        validate_patch({"issues": {"id": "I1"}})
    with pytest.raises(CaseValidationError, match="条目非法"):
        validate_patch({"issues": [{"id": "I1", "status": "不存在的状态"}]})  # type: ignore[dict-item]


def test_validate_patch_normalizes_and_returns() -> None:
    out = validate_patch({"name": " 改名后的案件 ", "cause": "买卖合同"})
    assert out["name"] == "改名后的案件"
    assert out["cause"] == "买卖合同"


def test_validate_patch_stage_status_and_timeline() -> None:
    """stageStatus 枚举（CaseData 无 validate_assignment，必须 patch 层拦）+ timeline 条目。"""
    assert validate_patch({"stageStatus": "pending_material"})["stageStatus"] == "pending_material"
    with pytest.raises(CaseValidationError, match="stageStatus"):
        validate_patch({"stageStatus": "archived"})
    with pytest.raises(CaseValidationError, match="stageStatus"):
        validate_patch({"stageStatus": 42})
    out = validate_patch(
        {"timeline": [{"date": "2026-01-01", "event": "签约", "ref": "E001", "tone": "conflict"}]}
    )
    assert out["timeline"][0].tone == "conflict"
    with pytest.raises(CaseValidationError, match="条目非法"):
        validate_patch({"timeline": [{"tone": "激烈"}]})  # tone 枚举外


def test_validate_patch_todos() -> None:
    """手动待办（v9.3 概述）：T 编号格式 + 整体替换 + 布尔/可空字段。"""
    out = validate_patch(
        {
            "todos": [
                {"id": "T1", "text": "起草证据目录", "due": "2026-12-21", "done": False},
                {"id": "T2", "text": "核对缴费凭证", "due": "", "done": True},
            ]
        }
    )
    assert out["todos"][0].text == "起草证据目录"
    assert out["todos"][1].done is True
    with pytest.raises(CaseValidationError, match="id 重复"):
        validate_patch({"todos": [{"id": "T1", "text": "a"}, {"id": "T1", "text": "b"}]})
    with pytest.raises(CaseValidationError, match="格式非法"):
        validate_patch({"todos": [{"id": "todo-1", "text": "a"}]})
    with pytest.raises(CaseValidationError, match="条目非法"):
        # done 须为布尔；pydantic 宽松模式接受 "yes"/"1" 等串，用必拒值
        validate_patch({"todos": [{"id": "T3", "done": "maybe"}]})


def test_validate_patch_info_scalars_v93() -> None:
    """v9.3 概述 15 字段补齐的 6 个新标量：入 PATCH 白名单、拒非字符串。"""
    out = validate_patch(
        {
            "executionCaseNo": "（2026）沪01执12号",
            "caseType": "民事一审",
            "filingDate": "2026-01-20",
            "expectedCloseDate": "",
            "remark": "倾向调解",
            "judge": "周某",
        }
    )
    assert out["judge"] == "周某"
    assert out["expectedCloseDate"] == ""
    with pytest.raises(CaseValidationError, match="须为字符串"):
        validate_patch({"filingDate": 20260120})


def test_validate_patch_ids_format_and_uniqueness() -> None:
    """数组条目 id 格式与数组内唯一（复核建议 5）。"""
    with pytest.raises(CaseValidationError, match="id 重复"):
        validate_patch(
            {
                "materials": [
                    {"id": "M001", "path": "materials/a.pdf"},
                    {"id": "M001", "path": "materials/b.pdf"},
                ]
            }
        )
    with pytest.raises(CaseValidationError, match="格式非法"):
        validate_patch({"materials": [{"id": "M1", "path": "materials/a.pdf"}]})
    with pytest.raises(CaseValidationError, match="格式非法"):
        validate_patch({"evidencePoints": [{"id": "E1", "kind": "FACT"}]})
    with pytest.raises(CaseValidationError, match="id 重复"):
        validate_patch({"issues": [{"id": "I1"}, {"id": "I1"}]})
    # 合法：M/E 定宽三位起步、≥1000 不定宽（M1000 边界），I/D/S 顺序编号
    out = validate_patch(
        {
            "materials": [
                {"id": "M002", "path": "materials/a.pdf"},
                {"id": "M1000", "path": "materials/big.pdf"},
            ],
            "evidencePoints": [{"id": "E001", "kind": "FACT"}, {"id": "E1000", "kind": "FACT"}],
            "issues": [{"id": "I3"}],
            "deadlines": [{"id": "D2"}],
            "searches": [{"id": "S1", "query": "x"}],
        }
    )
    assert out["materials"][0].id == "M002"
    assert out["materials"][1].id == "M1000"
    assert out["evidencePoints"][1].id == "E1000"


def test_validate_patch_reference_existence() -> None:
    """issueLinks / duplicateOf 引用必须存在于同 patch 或现有信封（复核建议 5）。"""
    # 同 patch 内闭合 → 通过
    out = validate_patch(
        {
            "issues": [{"id": "I1"}],
            "evidencePoints": [{"id": "E001", "kind": "FACT"}],
            "issueLinks": [{"issueId": "I1", "evidenceId": "E001", "relation": "proves"}],
        }
    )
    assert len(out["issueLinks"]) == 1
    # 引用不存在 → 拒绝
    with pytest.raises(CaseValidationError, match="争点不存在"):
        validate_patch(
            {
                "evidencePoints": [{"id": "E001", "kind": "FACT"}],
                "issueLinks": [{"issueId": "I9", "evidenceId": "E001", "relation": "proves"}],
            }
        )
    with pytest.raises(CaseValidationError, match="证据要点不存在"):
        validate_patch(
            {
                "issues": [{"id": "I1"}],
                "issueLinks": [{"issueId": "I1", "evidenceId": "E999", "relation": "proves"}],
            }
        )
    # 引用现有信封条目 → 通过
    existing = CaseData(
        issues=[Issue(id="I1")],
        evidencePoints=[EvidencePoint(id="E001", kind="FACT")],
        materials=[Material(id="M001", path="materials/a.pdf")],
    )
    out = validate_patch(
        {"issueLinks": [{"issueId": "I1", "evidenceId": "E001", "relation": "refutes"}]},
        existing,
    )
    assert out["issueLinks"][0].relation == "refutes"
    with pytest.raises(CaseValidationError, match="原始资料不存在"):
        validate_patch(
            {"materials": [{"id": "M002", "path": "materials/b.pdf", "duplicateOf": "M009"}]}
        )
    out = validate_patch(
        {"materials": [{"id": "M002", "path": "materials/b.pdf", "duplicateOf": "M001"}]}, existing
    )
    assert out["materials"][0].duplicateOf == "M001"


def test_validate_patch_material_path() -> None:
    """materials[].path 与 POST 同口径：只认 materials/ 前缀、拒 .. 段（对称校验）。"""
    with pytest.raises(CaseValidationError, match="path 非法"):
        validate_patch({"materials": [{"id": "M002", "path": "b.pdf"}]})
    with pytest.raises(CaseValidationError, match="path 非法"):
        validate_patch({"materials": [{"id": "M002", "path": "materials/../sessions/x.pdf"}]})
    with pytest.raises(CaseValidationError, match="path 非法"):
        validate_patch({"materials": [{"id": "M002", "path": "/etc/passwd"}]})
    out = validate_patch({"materials": [{"id": "M002", "path": "materials/合同/a.pdf"}]})
    assert out["materials"][0].path == "materials/合同/a.pdf"
