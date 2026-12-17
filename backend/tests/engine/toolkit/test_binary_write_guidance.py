"""二进制写入拦截文案的动态技能名契约。

历史 bug：文案硬编码「如 docx、pptx、excel-analysis」，但真实部署的是
officecli-docx 等。模型照着报错去激活 skill_name=docx → skill_not_in_scope，
又退回 write 写 .docx → 再被同一句文案拦，形成死循环。

本测试钉住：
1. 技能名从运行时 catalog 动态取，绝不硬编码假名；
2. catalog 缺失时降级为不举例，绝不编造；
3. 只举项目级技能、按后缀精确匹配优先、限量。
"""

from __future__ import annotations

from types import SimpleNamespace

from prismclaw.engine.toolkit.builtin.file_helpers import (
    _binary_write_guidance,
    office_skill_names_for_ext,
)


def _entry(name: str, description: str = "", expert: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        expert_name=expert,
        manifest=SimpleNamespace(description=description),
    )


class _Catalog:
    def __init__(self, entries: list[SimpleNamespace]) -> None:
        self._entries = entries

    def list_skill_entries(self) -> list[SimpleNamespace]:
        return self._entries


def test_no_catalog_never_invents_skill_names() -> None:
    text = _binary_write_guidance("write", ".docx")
    assert "docx、pptx、excel-analysis" not in text
    assert "（如" not in text  # 无名字时省略举例，不写"如 xxx"
    assert "办公文件技能" in text


def test_dynamic_names_appear_in_guidance() -> None:
    catalog = _Catalog([_entry("officecli-docx", "create Word docx files")])
    names = office_skill_names_for_ext(catalog, ".docx")
    assert names == ("officecli-docx",)
    text = _binary_write_guidance("write", ".docx", skill_names=names)
    assert "officecli-docx" in text
    assert "docx、pptx、excel-analysis" not in text


def test_exact_name_match_preferred_over_description() -> None:
    catalog = _Catalog(
        [
            _entry("officecli-academic-paper", "write academic docx papers"),
            _entry("word-writer", "for docx documents"),
            _entry("officecli-docx", "docx"),
        ]
    )
    names = office_skill_names_for_ext(catalog, ".docx")
    # word-writer 名字不含 docx，只靠 description 命中；officecli-docx 名字精确命中
    assert "officecli-docx" in names
    assert "word-writer" not in names  # 有精确命中时不用兜底


def test_expert_package_skills_excluded() -> None:
    catalog = _Catalog(
        [
            _entry("officecli-docx", "docx"),
            _entry("legal-docx", "docx", expert="contract-dispute-team"),
        ]
    )
    names = office_skill_names_for_ext(catalog, ".docx")
    assert names == ("officecli-docx",)
    assert "legal-docx" not in names


def test_matched_names_are_capped() -> None:
    catalog = _Catalog([_entry(f"docx-tool-{i}", "docx") for i in range(5)])
    assert len(office_skill_names_for_ext(catalog, ".docx")) <= 2


def test_catalog_error_degrades_safely() -> None:
    class Broken:
        def list_skill_entries(self) -> list[SimpleNamespace]:
            raise RuntimeError("boom")

    assert office_skill_names_for_ext(Broken(), ".docx") == ()
