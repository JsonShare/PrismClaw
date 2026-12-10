#!/usr/bin/env python3
"""Build or check the civil-dispute-law template index from package files only."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_ROOT = PACKAGE_ROOT / "references" / "civil-templates"
MANIFEST_PATH = TEMPLATE_ROOT / "templates.manifest.json"
INDEX_PATH = TEMPLATE_ROOT / "index.md"
FRONTMATTER_RE = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.S)

GROUP_DESCRIPTIONS = {
    "01-民间借贷": "借贷合意、交付流水、担保、还款对账、催告、借贷起诉与支付令。",
    "02-侵权损害": "普通人身/财产损害、赔偿清单、侵权起诉状和损失计算。",
    "03-物权与相邻共有": "返还原物、排除妨害、相邻关系、占有、共有事实与协商履行。",
    "04-消费争议": "消费协商投诉、起诉、退货退款及惩罚性赔偿审查。",
    "05-通用程序": "民事起诉/答辩/上诉、证据、鉴定、管辖、保全、调解确认与执行。",
}

GROUP_ROUTES = {
    "01-民间借贷": "civil-dispute-playbook → private-lending；civil-claim-calculation",
    "02-侵权损害": "civil-dispute-playbook → tort-damage；civil-claim-calculation",
    "03-物权与相邻共有": "civil-dispute-playbook → property-possession",
    "04-消费争议": "civil-dispute-playbook → consumer-disputes；civil-claim-calculation",
    "05-通用程序": "civil-litigation-procedure；civil-intake-evidence",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_frontmatter(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    match = FRONTMATTER_RE.match(text)
    if not match:
        return {}
    try:
        data = yaml.safe_load(match.group(1))
    except yaml.YAMLError:
        return {}
    return data if isinstance(data, dict) else {}


def normalize_frontmatter(path: Path, relative_path: str, group: str) -> None:
    """Make copied assets' package category/id match their actual location."""
    text = path.read_text(encoding="utf-8")
    match = FRONTMATTER_RE.match(text)
    if not match:
        return
    data = yaml.safe_load(match.group(1))
    if not isinstance(data, dict):
        return
    changed = False
    if data.get("category") != group:
        data.setdefault("source_category", data.get("category"))
        data["category"] = group
        changed = True
    expected_id = relative_path[:-3]
    if data.get("id") != expected_id:
        data.setdefault("source_id", data.get("id"))
        data["id"] = expected_id
        changed = True
    if data.get("package_updated_at") != "2026-12-08":
        data["package_updated_at"] = "2026-12-08"
        changed = True
    if not changed:
        return
    body = text[match.end() :]
    header = yaml.safe_dump(data, allow_unicode=True, sort_keys=False).strip()
    path.write_text(f"---\n{header}\n---\n\n{body.lstrip(chr(10))}", encoding="utf-8")


def collect(*, normalize: bool = False) -> dict[str, Any]:
    markdown_files = sorted(
        path
        for path in TEMPLATE_ROOT.rglob("*.md")
        if path != INDEX_PATH and path.is_file()
    )
    files: list[dict[str, Any]] = []
    docx_files: list[dict[str, Any]] = []
    groups = Counter(path.parent.relative_to(TEMPLATE_ROOT).as_posix().split("/")[0] for path in markdown_files)

    for path in markdown_files:
        rel = path.relative_to(TEMPLATE_ROOT).as_posix()
        group = path.parent.relative_to(TEMPLATE_ROOT).as_posix().split("/")[0]
        if normalize:
            normalize_frontmatter(path, rel, group)
        meta = read_frontmatter(path)
        docx_path = path.with_suffix(".docx")
        docx_rel = docx_path.relative_to(TEMPLATE_ROOT).as_posix() if docx_path.is_file() else None
        title = str(meta.get("title") or path.stem)
        files.append(
            {
                "path": rel,
                "source": rel,
                "sha256": sha256(path),
                "category": group,
                "title": title,
                "doc_type": str(meta.get("doc_type") or "未分类"),
                "source_corpus": meta.get("source_corpus", "未登记"),
                "docx": docx_rel,
            }
        )
        if docx_rel:
            docx_files.append(
                {
                    "path": docx_rel,
                    "markdown": rel,
                    "category": group,
                    "sha256": sha256(docx_path),
                }
            )

    ordered_groups = sorted(groups, key=lambda name: (name not in GROUP_DESCRIPTIONS, name))
    return {
        "schema_version": "1",
        "generator": "scripts/build_template_catalog.py",
        "package": "civil-dispute-law",
        "template_count": len(files),
        "markdown_count": len(files),
        "docx_count": len(docx_files),
        "groups": [
            {
                "id": group,
                "name": group,
                "template_count": groups[group],
                "description": GROUP_DESCRIPTIONS.get(group, "其他包内资料"),
            }
            for group in ordered_groups
        ],
        "files": files,
        "docx_files": docx_files,
        "source_note": "复制资产保留原 source_corpus/source_path/source_docx_sha256 作为构建期来源记录；运行时只读取本包文件，不依赖来源目录。新补写模板标记为本包补写、待法律核验。",
        "review_note": "模板未经逐件现行法核验，不得将来源登记或占位符视为法律意见；正式使用前须核对事实、法条、地方标准和法院要求。",
    }


def render_index(manifest: dict[str, Any]) -> str:
    lines = [
        "# civil-dispute-law 文书模板索引",
        "",
        f"共 **{manifest['template_count']}** 份 Markdown 模板/清单，其中 **{manifest['docx_count']}** 份同时附 Word 母版；分为 **{len(manifest['groups'])}** 组。",
        "",
        "> 本索引由 `scripts/build_template_catalog.py` 按实际文件生成，请勿手工编辑。",
        "> 所有链接均相对本 `references/civil-templates/` 目录；运行时只读本包，不引用其他专家包或外部运行时路径。",
        "> 模板均须按具体事实、现行法律、地方标准和受理法院要求复核。`{{字段}}` 为待填项，`[VERIFY:...]` / `[CITE:...]` 不得当作已核验结论。",
        "> “计算表/事实清单”用于整理和复算，不是可以直接提交的起诉状；没有 Word 母版的条目只提供 Markdown，不虚构转换文件。",
        "",
        "## 分组一览",
        "",
        "| 分组 | Markdown 份数 | Word 份数 | 用途 | 技能入口 |",
        "|---|---:|---:|---|---|",
    ]
    for group in manifest["groups"]:
        docx_count = sum(1 for item in manifest["docx_files"] if item["category"] == group["id"])
        lines.append(
            f"| [{group['id']}](#{group['id']}) | {group['template_count']} | {docx_count} | "
            f"{group['description']} | `{GROUP_ROUTES.get(group['id'], '按案由选择')}` |"
        )

    for group in manifest["groups"]:
        group_id = group["id"]
        lines.extend(
            [
                "",
                f"## {group_id}",
                "",
                group["description"],
                "",
                "| 模板/清单 | 类型 | 来源语料 | Markdown | Word 母版 |",
                "|---|---|---|---|---|",
            ]
        )
        for item in manifest["files"]:
            if item["category"] != group_id:
                continue
            md_link = f"[打开](<./{item['path']}>)"
            docx_link = f"[下载](<./{item['docx']}>)" if item["docx"] else "—"
            title = item["title"].replace("|", "\\|")
            doc_type = item["doc_type"].replace("|", "\\|")
            source = str(item["source_corpus"]).replace("|", "\\|")
            lines.append(f"| {title} | {doc_type} | {source} | {md_link} | {docx_link} |")

    lines.extend(
        [
            "",
            "## 使用与来源说明",
            "",
            "1. 先在对应案由专章确认适用条件，再按文书类型选择本索引；通用模板与要素式模板不得互相冒充。",
            "2. 起诉状、答辩状、保全和执行申请须与证据目录、金额计算表及程序期限表配套使用。",
            "3. 复制母版的原始来源语料、`source_path` 和 Word 哈希保留在各 Markdown frontmatter 与 `templates.manifest.json`；这些只是来源记录，不是包外读取指令。",
            "4. 本包补写的要素式文书、协商函、事实清单和计算表标为“本包补写/待法律核验”；未逐件生成 Word 版本。",
            "5. 新增、删除或改名模板后，在本包根目录运行 `python scripts/build_template_catalog.py` 更新索引与清单；校验是否过期可运行 `python scripts/build_template_catalog.py --check`。",
            "",
        ]
    )
    return "\n".join(lines)


PATH_ROOTS = ("references/", "skills/", "agents/", "scripts/", "tests/", "avatars/")
URI_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
MARKDOWN_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
FENCED_BLOCK_RE = re.compile(r"```.*?```", re.S)
INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
UNRESOLVED_TOKEN_RE = re.compile(r"[<>{}$*]|\.\.\.|~")


def _within_package(path: Path) -> bool:
    try:
        path.resolve().relative_to(PACKAGE_ROOT.resolve())
        return True
    except ValueError:
        return False


def _check_target(
    source_md: Path,
    target: str,
    *,
    base_dir: Path,
    kind: str,
    errors: list[str],
) -> None:
    clean = target.split("#", 1)[0].split("?", 1)[0]
    if not clean:
        return
    candidate = (base_dir / clean).resolve()
    location = source_md.relative_to(PACKAGE_ROOT)
    if not _within_package(candidate):
        errors.append(f"{kind} escapes package in {location}: {target}")
    elif not candidate.exists():
        errors.append(f"broken {kind} in {location}: {target}")


def check_package_links() -> tuple[list[str], int, int, int]:
    """Check every Markdown link and explicit package path in inline code.

    Markdown destinations are relative to the containing document. Inline code
    beginning with ./ or ../ is likewise document-relative; references/, skills/
    and the other declared roots are package-root-relative because skills are
    read from varying directory depths. Template group prefixes such as
    01-民间借贷/ resolve against TEMPLATE_ROOT. Bare index/manifest filenames
    are only checked next to the containing document; other bare titles and
    skill names remain conceptual text and are not treated as paths.
    """
    errors: list[str] = []
    markdown_count = 0
    code_count = 0
    markdown_files = sorted(
        path
        for path in PACKAGE_ROOT.rglob("*.md")
        if not any(
            part.startswith(".") or part == "__pycache__"
            for part in path.relative_to(PACKAGE_ROOT).parts
        )
    )
    for source_md in markdown_files:
        text = source_md.read_text(encoding="utf-8")
        for match in MARKDOWN_LINK_RE.finditer(text):
            raw = match.group(1).strip()
            if raw.startswith("<"):
                target = raw[1:].split(">", 1)[0].strip()
            else:
                target = raw.split(maxsplit=1)[0].strip()
            if not target or target.startswith("#") or URI_SCHEME_RE.match(target):
                continue
            if target.startswith("/"):
                errors.append(
                    f"absolute Markdown link in {source_md.relative_to(PACKAGE_ROOT)}: {target}"
                )
                continue
            markdown_count += 1
            _check_target(
                source_md,
                target,
                base_dir=source_md.parent,
                kind="Markdown link",
                errors=errors,
            )

        prose = FENCED_BLOCK_RE.sub("", text)
        for code_match in INLINE_CODE_RE.finditer(prose):
            for raw_token in code_match.group(1).split():
                token = raw_token.strip(" ,;，。；：()[]{}")
                if not token or UNRESOLVED_TOKEN_RE.search(token):
                    continue
                is_relative = token.startswith(("./", "../"))
                is_package_path = token.startswith(PATH_ROOTS)
                is_template_group = token.startswith(tuple(f"{n:02d}-" for n in range(1, 6)))
                is_bare_index = token in {"index.md", "templates.manifest.json"}
                if not (is_relative or is_package_path or is_template_group or is_bare_index):
                    continue
                if token.startswith("/") or token.startswith("~"):
                    continue
                code_count += 1
                if is_relative or is_bare_index:
                    base_dir = source_md.parent
                elif is_template_group:
                    base_dir = TEMPLATE_ROOT
                else:
                    base_dir = PACKAGE_ROOT
                _check_target(
                    source_md,
                    token,
                    base_dir=base_dir,
                    kind="inline-code path",
                    errors=errors,
                )
    return errors, len(markdown_files), markdown_count, code_count


def check_links(manifest: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    for item in manifest["files"]:
        path = TEMPLATE_ROOT / item["path"]
        if not path.is_file():
            errors.append(f"missing markdown: {item['path']}")
        if item["docx"] and not (TEMPLATE_ROOT / item["docx"]).is_file():
            errors.append(f"missing docx: {item['docx']}")
    link_errors, _, _, _ = check_package_links()
    errors.extend(link_errors)
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="check generated files without writing")
    parser.add_argument("--normalize", action="store_true", help="normalize copied frontmatter IDs/categories")
    args = parser.parse_args()

    if args.normalize and not args.check:
        collect(normalize=True)
    manifest = collect()
    index = render_index(manifest)
    errors = check_links(manifest)
    if args.check:
        if not MANIFEST_PATH.is_file() or json.loads(MANIFEST_PATH.read_text(encoding="utf-8")) != manifest:
            errors.append("templates.manifest.json is stale; run without --check")
        if not INDEX_PATH.is_file() or INDEX_PATH.read_text(encoding="utf-8") != index:
            errors.append("index.md is stale; run without --check")
    else:
        MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        INDEX_PATH.write_text(index, encoding="utf-8")

    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    _, md_files, md_links, code_paths = check_package_links()
    print(
        f"{'checked' if args.check else 'generated'} {manifest['template_count']} markdown templates, "
        f"{manifest['docx_count']} docx files, {len(manifest['groups'])} groups; "
        f"links: {md_links} Markdown links + {code_paths} explicit paths across {md_files} Markdown files"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
