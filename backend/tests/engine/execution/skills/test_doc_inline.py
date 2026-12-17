from __future__ import annotations

from pathlib import Path

from prismclaw.engine.execution.skills.doc_inline import _inline_referenced_docs


def _skill(tmp_path: Path, body: str) -> tuple[Path, Path]:
    skill_dir = tmp_path / "experts" / "contract-dispute-team" / "skills" / "drafting"
    skill_dir.mkdir(parents=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text(body, encoding="utf-8")
    package_root = skill_dir.parents[1]
    (package_root / ".plugin").mkdir()
    (package_root / ".plugin" / "plugin.json").write_text("{}", encoding="utf-8")
    return skill_file, package_root


def test_inlines_package_root_reference_with_relative_parent_segments(
    tmp_path: Path,
) -> None:
    skill_file, package_root = _skill(
        tmp_path,
        "见[模板](../../references/templates/complaint.md)。",
    )
    template = package_root / "references" / "templates" / "complaint.md"
    template.parent.mkdir(parents=True)
    template.write_text("# 起诉状模板\n真实正文", encoding="utf-8")

    rendered = _inline_referenced_docs(skill_file.read_text(), skill_file)

    assert "真实正文" in rendered
    assert "not found" not in rendered
    assert "## references/templates/complaint.md" in rendered


def test_inlines_skill_local_references_and_does_not_strip_parent_segments(
    tmp_path: Path,
) -> None:
    skill_file, _ = _skill(
        tmp_path,
        "读取 `references/local.md` 和 `../../references/root.md`。",
    )
    local = skill_file.parent / "references" / "local.md"
    local.parent.mkdir(parents=True)
    local.write_text("LOCAL CONTENT", encoding="utf-8")
    root = skill_file.parents[2] / "references" / "root.md"
    root.parent.mkdir(parents=True)
    root.write_text("ROOT CONTENT", encoding="utf-8")

    rendered = _inline_referenced_docs(skill_file.read_text(), skill_file)

    assert "LOCAL CONTENT" in rendered
    assert "ROOT CONTENT" in rendered


def test_bare_package_root_reference_falls_back_when_skill_local_is_absent(
    tmp_path: Path,
) -> None:
    skill_file, package_root = _skill(
        tmp_path,
        "读取 `references/domains/lending/substantive-rules.md`。",
    )
    shared = package_root / "references" / "domains" / "lending" / "substantive-rules.md"
    shared.parent.mkdir(parents=True)
    shared.write_text("SHARED PACKAGE RULES", encoding="utf-8")

    rendered = _inline_referenced_docs(skill_file.read_text(), skill_file)

    assert "SHARED PACKAGE RULES" in rendered
    assert "not found" not in rendered
    assert "## references/domains/lending/substantive-rules.md" in rendered


def test_missing_package_root_reference_reports_absolute_path(
    tmp_path: Path,
) -> None:
    skill_file, package_root = _skill(
        tmp_path,
        "见[缺失](../../references/missing.md)。",
    )

    rendered = _inline_referenced_docs(skill_file.read_text(), skill_file)

    assert str(package_root / "references" / "missing.md") in rendered
    assert "(not found)" in rendered
    assert "不要声称已经阅读" in rendered


def test_global_skill_cannot_expand_root_to_sibling_assets(tmp_path: Path) -> None:
    skill_dir = tmp_path / ".prismclaw" / "skills" / "global-skill"
    skill_dir.mkdir(parents=True)
    skill_file = skill_dir / "SKILL.md"
    skill_file.write_text("见[外部](../../experts/legal/references/secret.md)。", encoding="utf-8")
    sibling = tmp_path / ".prismclaw" / "experts" / "legal" / "references" / "secret.md"
    sibling.parent.mkdir(parents=True)
    sibling.write_text("SIBLING SECRET", encoding="utf-8")

    rendered = _inline_referenced_docs(skill_file.read_text(), skill_file)

    assert "SIBLING SECRET" not in rendered
    assert "path escapes package root" in rendered


def test_inlined_reference_substitutes_skill_dir_placeholder(tmp_path: Path) -> None:
    skill_file, _ = _skill(tmp_path, "读取 `references/local.md`。")
    local = skill_file.parent / "references" / "local.md"
    local.parent.mkdir(parents=True)
    local.write_text(
        'python3 "${SKILL_DIR}/scripts/check.py"',
        encoding="utf-8",
    )

    rendered = _inline_referenced_docs(skill_file.read_text(), skill_file)

    assert f'python3 "{skill_file.parent}/scripts/check.py"' in rendered
    assert "${SKILL_DIR}" not in rendered


def test_path_escape_is_not_inlined(tmp_path: Path) -> None:
    skill_file, _ = _skill(tmp_path, "见[外部](../../../../outside/secret.md)。")
    outside = tmp_path / "outside" / "secret.md"
    outside.parent.mkdir(parents=True)
    outside.write_text("SECRET", encoding="utf-8")

    rendered = _inline_referenced_docs(skill_file.read_text(), skill_file)

    assert "SECRET" not in rendered
    assert "path escapes package root" in rendered
