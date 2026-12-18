from prismclaw.schema.services import experts as codes
from prismclaw.schema.services.experts import ExpertError, ExpertErrorCode


def test_expert_error_codes_match_spec_without_duplicates() -> None:
    expected = {
        "LEGACY_SUITE_UNSUPPORTED",
        "EXPERT_UNAVAILABLE",
        "EXPERT_NOT_FOUND",
        "EXPERT_ID_AMBIGUOUS",
        "EXPERT_TOOL_SURFACE_EMPTY",
        "EXPERT_PROMPT_TRUNCATED",
        "SKILL_SELECTION_LIMIT",
        "EXTERNAL_SKILLS_CONFLICT",
        "TEAM_REGISTRY_UNAVAILABLE",
        "MANIFEST_AGENT_TOOLS_FORBIDDEN",
        "MANIFEST_AGENT_TOO_LONG",
        "MANIFEST_INVALID",
        "MANIFEST_EXPERT_HAS_HOOKS_OR_MCP",
    }

    members = ExpertErrorCode.__members__
    assert len(members) == 13
    assert set(members) == expected
    assert len(set(members.values())) == 13
    assert all(code.value == name for name, code in members.items())

    # 枚举是唯一事实源，不允许再沉淀同名的模块级字符串常量
    # （私有模块状态如 _NAME_PATTERN 不算常量副本）
    module_codes = {name for name in vars(codes) if name.isupper() and not name.startswith("_")}
    assert module_codes == set()


def test_expert_error_carries_code_message_and_detail() -> None:
    detail = {"expert_id": "missing-expert"}

    error = ExpertError(ExpertErrorCode.EXPERT_NOT_FOUND, "Expert not found", detail)

    assert error.code is ExpertErrorCode.EXPERT_NOT_FOUND
    assert error.message == "Expert not found"
    assert error.detail is detail
    assert str(error) == "Expert not found"
