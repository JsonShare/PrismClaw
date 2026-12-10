"""Offline integrity tests for the self-contained civil-dispute-law package."""

from __future__ import annotations

import csv
import importlib.util
import json
import shutil
import zipfile
from pathlib import Path

import yaml

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_ROOT = PACKAGE_ROOT / "references" / "civil-templates"


def _load_catalog_module():
    script = PACKAGE_ROOT / "scripts" / "build_template_catalog.py"
    spec = importlib.util.spec_from_file_location("civil_dispute_catalog", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_manifest_and_bilingual_declarations() -> None:
    raw = json.loads((PACKAGE_ROOT / ".plugin" / "plugin.json").read_text(encoding="utf-8"))
    assert raw["name"] == raw["agentName"] == "civil-dispute-law"
    assert raw["displayName"]["zh"] == "常见民事纠纷专家"
    assert (raw["categoryId"], raw["categoryName"]) == ("civil-family", "民事与家事")
    assert len(raw["tags"]) == len(raw["quickPrompts"]) == 3
    for item in [*raw["tags"], *raw["quickPrompts"]]:
        assert item["zh"] and item["en"]
    assert {Path(path).name for path in raw["skills"]} == {
        "civil-dispute-playbook",
        "civil-intake-evidence",
        "civil-claim-calculation",
        "civil-litigation-procedure",
    }


def test_template_manifest_matches_real_assets() -> None:
    manifest = json.loads((TEMPLATE_ROOT / "templates.manifest.json").read_text(encoding="utf-8"))
    assert manifest["package"] == "civil-dispute-law"
    assert manifest["template_count"] == len(manifest["files"]) == 39
    assert manifest["docx_count"] == len(manifest["docx_files"]) == 30
    for item in manifest["files"]:
        markdown = TEMPLATE_ROOT / item["path"]
        assert markdown.is_file() and markdown.stat().st_size > 200
        if item.get("docx"):
            assert markdown.with_suffix(".docx").is_file()
    for item in manifest["docx_files"]:
        docx = TEMPLATE_ROOT / item["path"]
        with zipfile.ZipFile(docx) as archive:
            assert archive.testzip() is None


def test_yaml_cases_and_csv_reference_existing_assets() -> None:
    data = yaml.safe_load((PACKAGE_ROOT / "tests" / "cases.yaml").read_text(encoding="utf-8"))
    cases = data["cases"]
    assert len(cases) == 9
    for case in cases:
        for relative in case.get("required_assets", []):
            assert (PACKAGE_ROOT / relative).is_file(), (case["id"], relative)
    with (
        PACKAGE_ROOT / "skills" / "civil-intake-evidence" / "references" / "evidence-register.csv"
    ).open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle))
    assert len(rows) == 2
    assert len(rows[0]) == len(rows[1])


def test_all_markdown_links_and_explicit_paths_resolve() -> None:
    catalog = _load_catalog_module()
    errors, markdown_files, markdown_links, code_paths = catalog.check_package_links()
    assert markdown_files == 55
    assert markdown_links >= 120
    assert code_paths >= 40
    assert errors == []


def test_link_checker_detects_bad_relative_path() -> None:
    catalog = _load_catalog_module()
    sandbox = PACKAGE_ROOT / "tests" / ".link-check-self-test"
    shutil.rmtree(sandbox, ignore_errors=True)
    source = sandbox / "skills" / "civil-example" / "SKILL.md"
    source.parent.mkdir(parents=True)
    try:
        source.write_text(
            "[bad relative link](../references/civil-templates/missing.md)\n\n"
            "`references/civil-templates/still-missing.md`\n",
            encoding="utf-8",
        )
        original_root = catalog.PACKAGE_ROOT
        catalog.PACKAGE_ROOT = sandbox
        try:
            errors, _, _, _ = catalog.check_package_links()
        finally:
            catalog.PACKAGE_ROOT = original_root
        assert any("missing.md" in error for error in errors)
        assert len(errors) == 2, errors
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)
