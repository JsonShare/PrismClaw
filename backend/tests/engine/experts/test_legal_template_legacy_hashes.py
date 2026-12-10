from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
SCRIPT_PATH = REPO_ROOT / "scripts" / "compile" / "legal_templates.py"
SPEC = importlib.util.spec_from_file_location("legal_templates_compile", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
templates = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = templates
SPEC.loader.exec_module(templates)


def test_legacy_record_requires_docx_hash_and_exact_keys(tmp_path: Path) -> None:
    md = tmp_path / "skills" / "drafting" / "references" / "template.md"
    md.parent.mkdir(parents=True)
    md.write_text("# template\n", encoding="utf-8")
    docx = md.with_suffix(".docx")
    docx.write_bytes(b"word-document")
    asset = templates.LegacyAsset(
        path=md.relative_to(tmp_path).as_posix(),
        sha256=templates.sha256(md),
        docx_sha256=templates.sha256(docx),
    )
    record = {
        "path": asset.path,
        "sha256": asset.sha256,
        "docx_sha256": asset.docx_sha256,
    }

    assert templates.verify_legacy_records("pkg", [record], [asset], tmp_path) == []

    missing_hash = {key: value for key, value in record.items() if key != "docx_sha256"}
    errors = templates.verify_legacy_records("pkg", [missing_hash], [asset], tmp_path)
    assert any("hash/Word 记录" in error for error in errors)

    extra_key = {**record, "ignored": "metadata"}
    errors = templates.verify_legacy_records("pkg", [extra_key], [asset], tmp_path)
    assert any("hash/Word 记录" in error for error in errors)
