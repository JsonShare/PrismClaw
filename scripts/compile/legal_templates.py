#!/usr/bin/env python3
"""把中心库文书模板编译下发到法律专家团 / 专家包，按分组组织并生成分组索引。

事实源：backend/.prismclaw/legal-templates/{14 分类}/*.md
        同名 .docx 为 Word 版式母版（当前启用的 117 份均必备，由读取边界校验）
配置：  backend/.prismclaw/legal-templates/catalog.yaml
产物：  backend/.prismclaw/experts/<包>/references/templates/<分类>/<模板>.md
        及同名 <模板>.docx（存在母版时）
        backend/.prismclaw/experts/<包>/references/templates/index.md
        backend/.prismclaw/experts/<包>/references/templates/templates.manifest.json
        backend/.prismclaw/experts/<包>/skills/<起草技能>/references/central-index.md

原则：
- 只做编译期原样复制（不改 frontmatter、不改正文），因此「副本 hash == 源 hash」可直接校验。
- 每包独立完整、不跨包引用；同一模板复制到多个包是设计（用户明确「重复必然且正常」）。
- 既有 skills/*/references/templates/ 下的自编模板保留原位，只在 index.md 单列。
- 可重复编译：按上一次 manifest 记录的文件清理旧产物后重建，不误删手工文件。
- 参考资料（spec §19）：`is_reference` 由正文零 `{{字段名}}` 占位在 scan_central 推导，
  索引单列标注；不移动语料、不改 hash、不新增配置段。

统一资产契约（spec §18）：
- 中心库资产由 CentralTemplate 表达；既有自编由 LegacyAsset（path + sha256）表达，
  数量以扫描结果为准。
  两类资产物理落点不同，编译链路只认这两个 dataclass，不再有 dict 隐式契约。
- 既有自编模板的 frontmatter 由运行时技能提示词消费，编译链路不解析、不改一个字节。
- 未核验状态门禁在 scan_central() 读取边界执行：main 的 build / --verify / --verify-hints
  三条路径都必经，不存在「改值重编译可绕过」的缺口。

用法：
  python3 scripts/compile/legal_templates.py                # 编译下发 + 生成技能级精简索引
  python3 scripts/compile/legal_templates.py --verify       # 校验副本/hash/索引/精简索引
  python3 scripts/compile/legal_templates.py --verify-hints # 跑 R5 断言（暗示语/组合/异文）

后两条只读，不写任何文件。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
CATALOG = ROOT / "backend/.prismclaw/legal-templates/catalog.yaml"
sys.path.insert(0, str(ROOT / "backend/src"))

LINK_RE = re.compile(r"\[(?:打开|Markdown|Word 母版)\]\(<\./([^>]+)>\)")
H2_RE = re.compile(r"^## (.+)$", re.M)
FIXED_H2 = {"分组一览", "既有自编模板（包内原有）"}
SLOT_RE = re.compile(r"\{\{[^}]+\}\}")
# 全呈现面共用的单一口径（spec §18.2.3）。用 `>` 引用行，不新增 `## ` 段：
# verify() 的 H2 集合断言只允许 FIXED_H2 + 分组标题。
UNREVIEWED_NOTICE = (
    "> 所有模板均未经执业律师按现行法条核验，"
    "成稿须附法律安全声明；`legal_basis` / `review_by` 仅为编写时参考登记，不构成已核验依据。"
)

REFERENCE_NOTICE = (
    "> 「（参考资料）」标注的条目为说明 / 速查类资产，正文无 `{{字段名}}` 占位，"
    "不可作为起草模板使用，仅供查阅。该标注由编译期按零占位客观推导，无需手工维护。"
)


def _title_cell(title: str, is_reference: bool) -> str:
    return f"{title}（参考资料）" if is_reference else title


# review 门禁（spec §18.2.2）：只允许未标注 / 待核验，禁止任何「已核验」态。
# drafted- 前缀是「自编补全」身份的独立锚点：它不由 status / source_corpus 推导，
# 且同时被 verify_hints 的异文断言与全局唯一性约束，无法只靠改两个字段蒙混。
REVIEW_STATUSES = frozenset({"", "needs_legal_review"})
SELF_AUTHORED_CORPUS = "自编补全"
DRAFTED_PREFIX = "drafted-"


@dataclass(frozen=True)
class CentralTemplate:
    """中心库模板的编译期统一表示。group 是分类目录名（路由主键），不做前缀清理。"""

    path: Path
    rel: str
    group: str
    title: str
    doc_type: str
    source_corpus: str
    source_license: str
    status: str
    asset_id: str
    schema_version: str
    sha256: str
    is_reference: bool
    source_docx: str = ""
    source_docx_sha256: str = ""

    @property
    def docx_rel(self) -> str:
        """中心库相对路径（分类/文件名.docx）；无 Word 母版时为空。"""
        return Path(self.rel).with_suffix(".docx").as_posix() if self.source_docx else ""


@dataclass(frozen=True)
class LegacyAsset:
    """包内自有模板：可位于 skills 或 references/templates，独立于中心库 manifest。"""

    path: str
    sha256: str
    docx_sha256: str | None = None

    @property
    def template_rel(self) -> str:
        """校验磁盘时使用的路径：包级模板相对 templates/，技能模板相对包根。"""
        if self.path.startswith("references/templates/"):
            return self.path.split("references/templates/", 1)[1]
        return self.path


def ensure_dir(path: Path) -> None:
    """只在目录不存在时创建：受限环境下对已存在目录调 mkdir 会误报 EEXIST。"""
    if not path.is_dir():
        path.mkdir(parents=True)


def managed_asset_path(tdir: Path, value: object) -> Path:
    """把 manifest 中的旧产物路径限制在 <分类>/<模板>.{md,docx}，禁止越界清理。"""
    if not isinstance(value, str) or not value:
        raise ValueError("路径为空或不是字符串")
    rel = Path(value)
    if (
        rel.is_absolute()
        or len(rel.parts) != 2
        or ".." in rel.parts
        or rel.suffix not in {".md", ".docx"}
    ):
        raise ValueError(f"非法受管路径 {value!r}")
    root = tdir.resolve()
    (tdir / rel).resolve(strict=False).relative_to(root)
    return tdir / rel


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _scalar(value: object) -> str:
    """frontmatter 标量归一化；嵌套字段（fields / legal_basis）不进 IR。"""
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def parse_frontmatter(text: str) -> dict:
    """用 yaml.safe_load 解析 frontmatter；两套语料格式都能由同一读取边界处理。"""
    if not text.startswith("---\n"):
        return {}
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}
    return yaml.safe_load(text[4:end]) or {}


def assert_review_invariants(source_root: Path, assets: list[CentralTemplate]) -> None:
    """读取边界门禁：未核验状态不可伪造（spec §18.2.2）。

    可靠事实源是 source_corpus / schema_version / status，不用 description 自由文本；
    用集合相等而非「恰好 13 份」魔数，避免下次补模板时给出无指导性的 FAIL。
    """
    errors: list[str] = []
    for a in assets:
        if a.status not in REVIEW_STATUSES:
            errors.append(f"{a.rel}: status 非法 {a.status!r}（只允许空或 needs_legal_review）")
        if a.schema_version != "1":
            errors.append(f"{a.rel}: schema_version={a.schema_version!r}（应为 1）")
        if not a.source_corpus:
            errors.append(f"{a.rel}: 缺 source_corpus")

    # 三方一致：status / source_corpus / asset_id 前缀必须指向同一批 13 份自编补全模板。
    # 只改 status 与 source_corpus 两个字段无法同时满足三方，绕过被堵住。
    pending = {a.rel for a in assets if a.status == "needs_legal_review"}
    corpus = {a.rel for a in assets if a.source_corpus == SELF_AUTHORED_CORPUS}
    anchor = {a.rel for a in assets if a.asset_id.startswith(DRAFTED_PREFIX)}
    if pending != corpus or pending != anchor:
        errors.append(
            "自编补全三方不一致："
            f"status {sorted(pending)} / corpus {sorted(corpus)} / anchor {sorted(anchor)}"
        )
    # 逐份交叉断言：给出精确文件，避免集合相等报错时不知道改哪一份。
    for a in assets:
        is_drafted = a.asset_id.startswith(DRAFTED_PREFIX)
        is_pending = a.status == "needs_legal_review"
        is_self = a.source_corpus == SELF_AUTHORED_CORPUS
        if not (is_drafted == is_pending == is_self):
            errors.append(
                f"{a.rel}: 自编补全身份不一致 "
                f"(asset_id={a.asset_id!r}, status={a.status!r}, corpus={a.source_corpus!r})"
            )

    seen: dict[str, str] = {}
    for a in assets:
        if not a.asset_id:
            continue
        if a.asset_id in seen:
            errors.append(f"asset_id 重复 {a.asset_id!r}: {seen[a.asset_id]} / {a.rel}")
        seen[a.asset_id] = a.rel

    # 当前启用模板均有成对 DOCX；路径必须同目录同名，hash 必须与磁盘一致。
    for a in assets:
        if bool(a.source_docx) != bool(a.source_docx_sha256):
            errors.append(f"{a.rel}: source_docx 与 source_docx_sha256 必须同时声明")
            continue
        if not a.source_docx:
            errors.append(f"{a.rel}: 启用模板缺少 source_docx")
            continue
        expected_name = Path(a.path.name).with_suffix(".docx").name
        if a.source_docx != expected_name:
            errors.append(f"{a.rel}: source_docx 必须为同目录的 {expected_name!r}")
        if not re.fullmatch(r"[0-9a-f]{64}", a.source_docx_sha256):
            errors.append(f"{a.rel}: source_docx_sha256 不是小写 SHA-256")
        docx_path = a.path.with_suffix(".docx")
        if not docx_path.is_file():
            errors.append(f"{a.rel}: Word 母版缺失 {docx_path.name}")
        elif sha256(docx_path) != a.source_docx_sha256:
            errors.append(f"{a.rel}: Word 母版 hash 与 frontmatter 不一致")

    declared_docx = {a.path.with_suffix(".docx") for a in assets if a.source_docx}
    disk_docx = {p for p in source_root.glob("*/*.docx") if p.is_file()}
    for p in sorted(disk_docx - declared_docx):
        errors.append(f"{p.parent.name}/{p.name}: 未在 Markdown frontmatter 登记的 Word 母版")

    if errors:
        print(f"FAIL 中心库资产契约 {len(errors)} 项：", file=sys.stderr)
        for e in errors:
            print(f"  - {e}", file=sys.stderr)
        raise SystemExit(1)


def scan_central(
    source_root: Path, exclude: set[str]
) -> tuple[list[CentralTemplate], dict[str, list[CentralTemplate]]]:
    """中心库唯一读取入口：一次扫描 → IR → 门禁 → 分组视图。

    `is_reference` 由正文零占位推导，不依赖手工清单；门禁在此执行，
    因此 main 的三条路径（build / --verify / --verify-hints）都必经。
    """
    assets: list[CentralTemplate] = []
    for cat_dir in sorted(p for p in source_root.iterdir() if p.is_dir()):
        for f in sorted(cat_dir.glob("*.md")):
            if f.name in exclude:
                continue
            raw = f.read_text(encoding="utf-8")
            meta = parse_frontmatter(raw)
            end = raw.find("\n---\n", 4)
            body = raw[end + 5 :] if end >= 0 else raw
            assets.append(
                CentralTemplate(
                    path=f,
                    rel=f"{cat_dir.name}/{f.name}",
                    group=cat_dir.name,
                    title=_scalar(meta.get("title")) or f.stem,
                    doc_type=_scalar(meta.get("doc_type")),
                    source_corpus=_scalar(meta.get("source_corpus")),
                    source_license=_scalar(meta.get("source_license")),
                    status=_scalar(meta.get("status")),
                    asset_id=_scalar(meta.get("asset_id")),
                    schema_version=_scalar(meta.get("schema_version")),
                    sha256=sha256(f),
                    is_reference=not bool(SLOT_RE.search(body)),
                    source_docx=_scalar(meta.get("source_docx")),
                    source_docx_sha256=_scalar(meta.get("source_docx_sha256")),
                )
            )
    assert_review_invariants(source_root, assets)
    by_cat: dict[str, list[CentralTemplate]] = defaultdict(list)
    for a in assets:
        by_cat[a.group].append(a)
    return assets, dict(by_cat)


def scan_legacy(pkg_root: Path, managed_rels: set[str] | None = None) -> list[LegacyAsset]:
    """扫描未被中心库 files 清单接管的包内 Markdown 模板。

    兼容旧的 skills/**/references/templates 与包级 references/templates 两种位置；
    已编译的中心库副本通过 managed_rels 排除，不重复登记。
    """
    managed_rels = managed_rels or set()
    out: list[LegacyAsset] = []
    for f in sorted(pkg_root.rglob("*.md")):
        if not f.is_file() or f.name == "index.md":
            continue
        rel = f.relative_to(pkg_root).as_posix()
        if rel.startswith("references/templates/"):
            pass
        elif rel.startswith("skills/") and "/references/templates/" in f"/{rel}":
            # 技能内既有模板保留原位；references 根下的 central-index 等派生文件不算模板。
            after_skills = rel.split("skills/", 1)[1]
            parts = Path(after_skills).parts
            if len(parts) < 4 or parts[1:3] != ("references", "templates"):
                continue
        else:
            continue
        template_rel = rel.split("references/templates/", 1)[-1]
        if template_rel in managed_rels:
            continue
        docx = f.with_suffix(".docx")
        out.append(
            LegacyAsset(
                path=rel,
                sha256=sha256(f),
                docx_sha256=sha256(docx) if docx.is_file() else None,
            )
        )
    return out


def load_config() -> dict:
    cfg = yaml.safe_load(CATALOG.read_text(encoding="utf-8"))
    if not isinstance(cfg, dict):
        raise SystemExit("catalog.yaml 格式错误：顶层必须是映射")
    for key in ("source", "target", "category_packages", "full_copy_packages"):
        if key not in cfg:
            raise SystemExit(f"catalog.yaml 缺少 {key}")
    return cfg


def resolve_packages(
    cfg: dict, by_cat: dict[str, list[CentralTemplate]], target_root: Path
) -> dict[str, list[str]]:
    """算出每个目标包应有哪些分类；同时校验配置与磁盘的一致性。"""
    all_cats = set(by_cat)
    mapping: dict[str, list[str]] = cfg["category_packages"]
    mapped_cats = set(mapping)
    if mapped_cats != all_cats:
        raise SystemExit(
            f"catalog 分类与磁盘不一致：缺少映射={sorted(all_cats - mapped_cats)}，"
            f"多余映射={sorted(mapped_cats - all_cats)}"
        )

    full = set(cfg["full_copy_packages"])
    pkg_cats: dict[str, set[str]] = defaultdict(set)
    for cat, pkgs in mapping.items():
        for pkg in pkgs:
            pkg_cats[pkg].add(cat)
    for pkg in full:
        pkg_cats[pkg] = set(all_cats)

    for pkg in sorted(pkg_cats):
        if not (target_root / pkg).is_dir():
            raise SystemExit(f"目标专家包不存在：{target_root / pkg}")

    covered: set[str] = set()
    for cat, pkgs in mapping.items():
        if pkgs:
            covered.add(cat)
    if full:
        covered |= all_cats
    uncovered = all_cats - covered
    if uncovered:
        raise SystemExit(f"以下分类模板无任何归宿：{sorted(uncovered)}")

    return {pkg: sorted(cats) for pkg, cats in sorted(pkg_cats.items())}


def render_index(
    pkg: str, cats: list[str], by_cat: dict[str, list[CentralTemplate]], legacy: list[LegacyAsset]
) -> str:
    total = sum(len(by_cat[c]) for c in cats)
    lines = [
        f"# {pkg} 文书模板索引",
        "",
        f"共 **{total}** 份模板，按 **{len(cats)}** 个分组组织。",
        "",
        "> 本文件为包内模板索引，请勿手工编辑。",
        "> 模板目录为本包 `references/templates/`；运行时只读本目录，不跨包引用。",
        UNREVIEWED_NOTICE,
        REFERENCE_NOTICE,
        "> 下表「相对路径」相对本 `references/templates/` 目录；",
        "> 「既有自编模板」分组的相对路径相对**包根目录**。",
        "",
        "## 分组一览",
        "",
        "| 分组 | 份数 | 说明 |",
        "|---|---|---|",
    ]
    for cat in cats:
        lines.append(f"| {cat} | {len(by_cat[cat])} | 本包分类目录 `{cat}/` |")
    lines.append("")
    for cat in cats:
        lines.append(f"## {cat}")
        lines.append("")
        lines.append("| 模板 | 文书类型 | 来源语料 | 相对路径 |")
        lines.append("|---|---|---|---|")
        for a in by_cat[cat]:
            title = a.title
            # 中心库部分 title 带了分类前缀（如「个人债务/破产申请指导」），
            # 在已按分类分组的索引里是冗余噪音；仅清理显示层，不改语料、不改 IR。
            prefix = f"{cat}/"
            if title.startswith(prefix):
                title = title[len(prefix) :]
            word_link = (
                f" · [Word 母版](<./{cat}/{Path(a.path.name).with_suffix('.docx').name}>)"
                if a.source_docx
                else ""
            )
            lines.append(
                f"| {_title_cell(title, a.is_reference)} | {a.doc_type} | {a.source_corpus} | "
                f"[Markdown](<./{cat}/{a.path.name}>){word_link} |"
            )
        lines.append("")
    if legacy:
        lines.append("## 既有自编模板（包内原有）")
        lines.append("")
        lines.append(
            "以下为专家包原有自编模板，保留原位，不覆盖、不消歧；"
            "与本包其他模板适用同一未核验声明（见本页顶部）。"
        )
        lines.append("")
        lines.append("| 模板 | 相对路径（相对包根） |")
        lines.append("|---|---|")
        for a in legacy:
            lines.append(f"| {Path(a.path).stem} | `{a.path}` |")
        lines.append("")
    return "\n".join(lines)


def render_source_index(cfg: dict, by_cat: dict[str, list[CentralTemplate]]) -> str:
    """渲染中心库 INDEX.md；build 与 verify 共用，份数与链接不再手工维护。"""
    total = sum(len(items) for items in by_cat.values())
    lines = [
        "# 文书模板索引",
        "",
        f"共 {total} 份模板。每份提供 Markdown 链接；有 Word 母版时另附 DOCX 链接。",
        "",
        "> 本文件由 `scripts/compile/legal_templates.py` 从中心库编译生成，请勿手工编辑。",
        UNREVIEWED_NOTICE,
        REFERENCE_NOTICE,
        "",
    ]
    for cat in sorted(by_cat):
        lines += [
            f"## {cat}",
            "",
            "| 标题 | 文书类型 | 来源 | 许可证 | 正文 / 版式母版 |",
            "|---|---|---|---|---|",
        ]
        for a in by_cat[cat]:
            word_link = (
                f" · [Word 母版](<./{cat}/{Path(a.path.name).with_suffix('.docx').name}>)"
                if a.source_docx
                else ""
            )
            lines.append(
                f"| {_title_cell(a.title, a.is_reference)} | {a.doc_type} | {a.source_corpus} | "
                f"{a.source_license} | [Markdown](<./{cat}/{a.path.name}>){word_link} |"
            )
        lines.append("")
    return "\n".join(lines)


def build(
    cfg: dict,
    assets: list[CentralTemplate],
    by_cat: dict[str, list[CentralTemplate]],
    pkg_cats: dict[str, list[str]],
) -> None:
    target_root = ROOT / cfg["target"]["root"]
    templates_dir = cfg["target"]["templates_dir"]
    index_name = cfg["target"]["index_file"]
    manifest_name = cfg["target"]["manifest_file"]

    print(f"事实源：{len(assets)} 份模板 / {len(by_cat)} 个分类")
    print(f"目标包：{len(pkg_cats)} 个（含专家团 {sorted(set(cfg['full_copy_packages']))}）")
    print()

    global_files: set[str] = set()
    for pkg, cats in pkg_cats.items():
        pkg_root = target_root / pkg
        tdir = pkg_root / templates_dir
        manifest_path = tdir / manifest_name

        try:
            pkg_root.resolve().relative_to(target_root.resolve())
            tdir.resolve(strict=False).relative_to(pkg_root.resolve())
        except ValueError as exc:
            raise SystemExit(f"{pkg}: 包目录或模板目录越出目标根目录：{exc}") from exc
        try:
            planned_paths = [
                managed_asset_path(tdir, a.rel) for cat in cats for a in by_cat[cat]
            ] + [
                managed_asset_path(tdir, a.docx_rel)
                for cat in cats
                for a in by_cat[cat]
                if a.source_docx
            ]
        except ValueError as exc:
            raise SystemExit(f"{pkg}: 计划写入路径非法：{exc}") from exc
        for dst in planned_paths:
            if dst.parent.is_symlink():
                raise SystemExit(f"{pkg}: 分类目录不能是符号链接 {dst.parent.name}")

        # 按上一次 manifest 清理旧产物，避免重复编译留下孤儿文件
        if manifest_path.exists():
            old = json.loads(manifest_path.read_text(encoding="utf-8"))
            old_entries = []
            for collection in ("files", "docx_files"):
                entries = old.get(collection, [])
                if not isinstance(entries, list):
                    raise SystemExit(f"{pkg}: 旧 manifest 的 {collection} 不是列表")
                old_entries.extend(entries)
            old_paths = []
            for rel in old_entries:
                try:
                    old_paths.append(managed_asset_path(tdir, rel.get("path")))
                except (AttributeError, ValueError) as exc:
                    raise SystemExit(f"{pkg}: 旧 manifest 含非法清理路径：{exc}") from exc
            for fp in old_paths:
                if fp.is_file():
                    fp.unlink()
                # 旧 manifest 只记录 Markdown；同名 DOCX 也要随旧产物清理。
                if fp.suffix == ".md" and fp.with_suffix(".docx").is_file():
                    fp.with_suffix(".docx").unlink()
        ensure_dir(tdir)
        files: list[dict] = []
        docx_files: list[dict] = []
        for cat in cats:
            dst_dir = tdir / cat
            ensure_dir(dst_dir)
            for a in by_cat[cat]:
                dst = dst_dir / a.path.name
                shutil.copyfile(a.path, dst)
                files.append(
                    {
                        "path": a.rel,
                        "source": a.rel,
                        "sha256": sha256(dst),
                        "source_sha256": a.sha256,
                        "category": cat,
                        "title": a.title,
                        "doc_type": a.doc_type,
                        "source_corpus": a.source_corpus,
                    }
                )
                global_files.add(a.rel)
                if a.source_docx:
                    docx_src = a.path.with_suffix(".docx")
                    docx_dst = dst.with_suffix(".docx")
                    shutil.copyfile(docx_src, docx_dst)
                    docx_files.append(
                        {
                            "path": a.docx_rel,
                            "source": a.docx_rel,
                            "sha256": sha256(docx_dst),
                            "source_sha256": sha256(docx_src),
                            "category": cat,
                            "markdown": a.rel,
                        }
                    )

        legacy = scan_legacy(pkg_root, {item.rel for cat in cats for item in by_cat[cat]})
        (tdir / index_name).write_text(
            render_index(pkg, cats, by_cat, legacy),
            encoding="utf-8",
        )
        manifest = {
            "generator": "scripts/compile/legal_templates.py",
            "package": pkg,
            "groups": cats,
            "template_count": len(files),
            "docx_count": len(docx_files),
            "legacy_count": len(legacy),
            "files": files,
            "docx_files": docx_files,
            "legacy_templates": [
                {
                    "path": a.path,
                    "sha256": a.sha256,
                    **({"docx_sha256": a.docx_sha256} if a.docx_sha256 else {}),
                }
                for a in legacy
            ],
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        print(
            f"  {pkg:<20} 分组 {len(cats):>2}  模板 {len(files):>3}  "
            f"Word 母版 {len(docx_files):>3}  既有自编 {len(legacy):>2}"
        )

    source_all = {a.rel for a in assets}
    missing = source_all - global_files
    print()
    print(
        f"累计副本 {sum(sum(len(by_cat[c]) for c in cats) for cats in pkg_cats.values())} 份；"
        f"中心库覆盖 {len(global_files)}/{len(source_all)} 份"
    )
    if missing:
        raise SystemExit(f"有模板未被任何包引入：{sorted(missing)}")
    print(f"OK 编译下发完成，{len(source_all)} 份全覆盖")


def build_source_index(cfg: dict, by_cat: dict[str, list[CentralTemplate]]) -> None:
    path = ROOT / cfg["source"]["root"] / "INDEX.md"
    path.write_text(render_source_index(cfg, by_cat), encoding="utf-8")
    print(f"  中心库 INDEX.md 已生成（{sum(len(v) for v in by_cat.values())} 条）")


def verify_source_index(
    cfg: dict, by_cat: dict[str, list[CentralTemplate]], errors: list[str]
) -> None:
    """门禁：中心库 INDEX.md 必须与编译结果逐字一致，且链接集合 == 磁盘模板集合。"""
    path = ROOT / cfg["source"]["root"] / "INDEX.md"
    if not path.is_file():
        errors.append("中心库 INDEX.md 缺失")
        return
    text = path.read_text(encoding="utf-8")
    if text != render_source_index(cfg, by_cat):
        errors.append("中心库 INDEX.md 与磁盘模板不一致（须重跑编译）")
    links = {m.group(1) for m in LINK_RE.finditer(text)}
    disk = {a.rel for a in (x for items in by_cat.values() for x in items)}
    disk |= {a.docx_rel for items in by_cat.values() for a in items if a.source_docx}
    if links != disk:
        errors.append(
            "INDEX.md 链接与磁盘不一致"
            f"（多 {sorted(links - disk)[:3]} / 少 {sorted(disk - links)[:3]}）"
        )


def verify_legacy_records(
    pkg: str,
    recorded_legacy: object,
    legacy_assets: list[LegacyAsset],
    package_root: Path,
) -> list[str]:
    """Compare every legacy MD/DOCX hash, including optional DOCX presence."""
    errors: list[str] = []
    if not isinstance(recorded_legacy, list):
        return [f"{pkg}: legacy_templates 不是列表（须重跑编译）"]
    legacy_by_path = {asset.path: asset for asset in legacy_assets}
    recorded_by_path = {
        item["path"]: item
        for item in recorded_legacy
        if isinstance(item, dict) and isinstance(item.get("path"), str)
    }
    same_paths = set(recorded_by_path) == set(legacy_by_path)
    if len(recorded_by_path) != len(recorded_legacy) or not same_paths:
        errors.append(f"{pkg}: 既有自编模板清单与磁盘不一致（须重跑编译）")
    for rel, current in legacy_by_path.items():
        legacy = recorded_by_path.get(rel)
        if legacy is None:
            continue
        expected_record = {"path": current.path, "sha256": current.sha256}
        if current.docx_sha256:
            expected_record["docx_sha256"] = current.docx_sha256
        if set(legacy) != set(expected_record) or any(
            legacy.get(key) != value for key, value in expected_record.items()
        ):
            errors.append(f"{pkg}: 既有自编模板 hash/Word 记录与磁盘不一致 {rel}（须重跑编译）")
        md_path = package_root / rel
        if not md_path.is_file():
            errors.append(f"{pkg}: 既有自编模板丢失 {rel}")
        elif sha256(md_path) != current.sha256:
            errors.append(f"{pkg}: 既有自编模板被改动 {rel}")
        docx_path = md_path.with_suffix(".docx")
        if current.docx_sha256 is not None and (
            not docx_path.is_file() or sha256(docx_path) != current.docx_sha256
        ):
            errors.append(f"{pkg}: 既有自编 Word 模板丢失或被改动 {rel}")
    return errors


def verify(
    cfg: dict,
    assets: list[CentralTemplate],
    by_cat: dict[str, list[CentralTemplate]],
    pkg_cats: dict[str, list[str]],
) -> None:
    source_root = ROOT / cfg["source"]["root"]
    target_root = ROOT / cfg["target"]["root"]
    templates_dir = cfg["target"]["templates_dir"]
    index_name = cfg["target"]["index_file"]
    manifest_name = cfg["target"]["manifest_file"]

    errors: list[str] = []
    covered: set[str] = set()
    by_rel = {a.rel: a for a in assets}

    for pkg, cats in pkg_cats.items():
        tdir = target_root / pkg / templates_dir
        manifest_path = tdir / manifest_name
        index_path = tdir / index_name
        if not manifest_path.is_file():
            errors.append(f"{pkg}: 缺 manifest")
            continue
        if not index_path.is_file():
            errors.append(f"{pkg}: 缺 index.md")
            continue
        mf = json.loads(manifest_path.read_text(encoding="utf-8"))
        if mf.get("package") != pkg:
            errors.append(f"{pkg}: manifest package 字段与目标包不一致")
        if mf.get("groups") != cats:
            errors.append(f"{pkg}: manifest 分组与 catalog 不一致")
        file_entries = mf.get("files")
        if not isinstance(file_entries, list):
            errors.append(f"{pkg}: manifest files 不是列表")
            file_entries = []
        mf["files"] = file_entries
        if mf.get("template_count") != len(file_entries):
            errors.append(f"{pkg}: template_count 与 files 数量不一致")
        docx_entries = mf.get("docx_files")
        if not isinstance(docx_entries, list):
            errors.append(f"{pkg}: manifest 缺 docx_files（须重跑编译）")
            docx_entries = []
        if mf.get("docx_count") != len(docx_entries):
            errors.append(f"{pkg}: docx_count 与 docx_files 数量不一致")

        legacy_assets = scan_legacy(
            target_root / pkg,
            {a.rel for cat in cats for a in by_cat[cat]},
        )
        package_legacy = [a for a in legacy_assets if a.path.startswith("references/templates/")]
        expected_md = {a.rel for cat in cats for a in by_cat[cat]}
        expected_disk_md = expected_md | {a.template_rel for a in package_legacy}
        md_paths = [f.get("path") for f in file_entries if isinstance(f, dict)]
        if len(md_paths) != len(set(md_paths)):
            errors.append(f"{pkg}: Markdown manifest 含重复 path")
        if set(md_paths) != expected_md:
            errors.append(
                f"{pkg}: Markdown manifest 与应有模板不一致"
                f"（多 {sorted(set(md_paths) - expected_md)[:3]} / "
                f"少 {sorted(expected_md - set(md_paths))[:3]}）"
            )
        for f in mf["files"]:
            if not isinstance(f, dict):
                errors.append(f"{pkg}: files 含非法条目")
                continue
            rel = f.get("path", "")
            source_rel = f.get("source", "")
            a = by_rel.get(rel)
            if a is None or source_rel != rel or f.get("category") != Path(rel).parent.name:
                errors.append(f"{pkg}: Markdown 条目与中心库模板关联不一致 {rel}")
            if a is not None and f.get("source_sha256") != a.sha256:
                errors.append(f"{pkg}: Markdown source_sha256 与中心库不符 {rel}")
            try:
                dst = managed_asset_path(tdir, rel)
            except ValueError as exc:
                errors.append(f"{pkg}: Markdown 非法路径 {exc}")
                continue
            if dst.parent.is_symlink():
                errors.append(f"{pkg}: 分类目录不能是符号链接 {dst.parent.name}")
                continue
            if not dst.is_file():
                errors.append(f"{pkg}: 副本缺失 {rel}")
                continue
            actual_hash = sha256(dst)
            if a is not None and actual_hash != a.sha256:
                errors.append(f"{pkg}: 副本与中心库 Markdown 不一致 {rel}")
            if actual_hash != f.get("sha256"):
                errors.append(f"{pkg}: 副本 hash 与 manifest 不符 {rel}")
            if a is not None and source_rel == rel:
                src = source_root / source_rel
                if not src.is_file():
                    errors.append(f"{pkg}: 源文件缺失 {source_rel}")
                elif sha256(src) != f.get("source_sha256"):
                    errors.append(f"{pkg}: 源 hash 变化 {source_rel}")
            covered.add(source_rel)

        disk_md = {
            p.relative_to(tdir).as_posix()
            for p in tdir.rglob("*.md")
            if p.is_file() and p != index_path
        }
        if disk_md != expected_disk_md:
            errors.append(
                f"{pkg}: 磁盘 Markdown 与编译清单不一致"
                f"（孤儿 {sorted(disk_md - expected_disk_md)[:3]} / "
                f"缺失 {sorted(expected_disk_md - disk_md)[:3]}）"
            )

        text = index_path.read_text(encoding="utf-8")
        expected = render_index(pkg, cats, by_cat, list(legacy_assets))
        if text != expected:
            errors.append(f"{pkg}: index.md 与编译结果不一致（须重跑编译）")
        if "source_root" in mf:
            errors.append(f"{pkg}: manifest 不应记录中心库 source_root")
        for forbidden in ("中心库", "legal-templates", "legal-document-templates"):
            if forbidden in text:
                errors.append(f"{pkg}: index.md 不应出现中心库回引 {forbidden!r}")
        links = {m.group(1) for m in LINK_RE.finditer(text)}
        paths = {f["path"] for f in mf["files"]} | {f["path"] for f in docx_entries}
        if links != paths:
            errors.append(
                f"{pkg}: index 条目与副本不一致"
                f"（多 {sorted(links - paths)} / 少 {sorted(paths - links)}）"
            )
        h2 = {m.group(1) for m in H2_RE.finditer(text)} - FIXED_H2
        if h2 != set(cats):
            errors.append(f"{pkg}: index 分组标题与 manifest 不一致（{sorted(h2)} vs {cats}）")

        expected_docx = {a.docx_rel for cat in cats for a in by_cat[cat] if a.source_docx}
        expected_disk_docx = expected_docx | {
            Path(a.template_rel).with_suffix(".docx").as_posix()
            for a in package_legacy
            if a.docx_sha256
        }
        docx_paths = [f.get("path") for f in docx_entries if isinstance(f, dict)]
        if len(docx_paths) != len(set(docx_paths)):
            errors.append(f"{pkg}: DOCX manifest 含重复 path")
        if set(docx_paths) != expected_docx:
            errors.append(
                f"{pkg}: DOCX manifest 与应有母版不一致"
                f"（多 {sorted(set(docx_paths) - expected_docx)[:3]} / "
                f"少 {sorted(expected_docx - set(docx_paths))[:3]}）"
            )
        for f in docx_entries:
            if not isinstance(f, dict):
                errors.append(f"{pkg}: docx_files 含非法条目")
                continue
            rel = f.get("path", "")
            source_rel = f.get("source", "")
            markdown_rel = f.get("markdown", "")
            a = by_rel.get(markdown_rel)
            expected_rel = a.docx_rel if a is not None else ""
            if (
                not expected_rel
                or rel != expected_rel
                or source_rel != expected_rel
                or f.get("category") != Path(rel).parent.name
                or Path(rel).stem != Path(markdown_rel).stem
            ):
                errors.append(f"{pkg}: Word 条目与 Markdown 关联不一致 {rel}")
            if a is not None and f.get("source_sha256") != a.source_docx_sha256:
                errors.append(f"{pkg}: Word source_sha256 与 frontmatter 不符 {rel}")
            try:
                dst = managed_asset_path(tdir, rel)
            except ValueError as exc:
                errors.append(f"{pkg}: Word 非法路径 {exc}")
                continue
            if dst.parent.is_symlink():
                errors.append(f"{pkg}: 分类目录不能是符号链接 {dst.parent.name}")
                continue
            if not dst.is_file():
                errors.append(f"{pkg}: Word 副本缺失 {rel}")
                continue
            actual_hash = sha256(dst)
            if a is not None and actual_hash != a.source_docx_sha256:
                errors.append(f"{pkg}: Word 副本与中心库母版不一致 {rel}")
            if actual_hash != f.get("sha256"):
                errors.append(f"{pkg}: Word 副本 hash 与 manifest 不符 {rel}")
            if a is not None and source_rel == expected_rel:
                src = source_root / source_rel
                if not src.is_file():
                    errors.append(f"{pkg}: Word 源文件缺失 {source_rel}")
                elif sha256(src) != f.get("source_sha256"):
                    errors.append(f"{pkg}: Word 源 hash 变化 {source_rel}")
        disk_docx = {p.relative_to(tdir).as_posix() for p in tdir.rglob("*.docx") if p.is_file()}
        if disk_docx != expected_disk_docx:
            errors.append(
                f"{pkg}: 磁盘 DOCX 与编译清单不一致"
                f"（孤儿 {sorted(disk_docx - expected_disk_docx)[:3]} / "
                f"缺失 {sorted(expected_disk_docx - disk_docx)[:3]}）"
            )

        errors.extend(
            verify_legacy_records(
                pkg,
                mf.get("legacy_templates", []),
                legacy_assets,
                target_root / pkg,
            )
        )

    source_all = {a.rel for a in assets}
    uncovered = source_all - covered
    if uncovered:
        errors.append(f"中心库有 {len(uncovered)} 份模板未被任何包引入：{sorted(uncovered)[:5]}")

    verify_source_index(cfg, by_cat, errors)
    verify_central_index(cfg, by_cat, pkg_cats, errors)

    print(f"校验：{len(assets)} 份源模板 / {len(pkg_cats)} 个目标包 / 已覆盖 {len(covered)} 份")
    if errors:
        print(f"FAIL {len(errors)} 项：")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)
    print(
        "OK 九项门禁全绿：覆盖率、hash、包级/中心库索引逐字、分组、技能级精简索引、"
        "既有资产（含参考资料标注）、专家包无中心库回引"
    )


# ---- v3: R5 断言与技能级精简索引 -----------------------------------------

DRAFTING_SKILLS = {
    "legal-team": "legal-document-drafting",
    "litigation-law": "litigation-drafting",
}

SUB_TYPES = {
    "CIVIL_SUB": ["起诉状", "答辩状"],
    "EXEC_SUB": ["申请书"],
    "CRIMINAL_SUB": ["自诉状", "答辩状"],
}


def _estimate_tokens(text: str) -> int:
    """与 doc_inline 同一 CJK 感知口径；导入失败即显式报错，不臆造估算值。"""
    from prismclaw.schema.shared.utils import estimate_tokens

    return int(estimate_tokens(text))


def verify_hints(cfg: dict, assets: list[CentralTemplate]) -> None:
    """R5：传统文书入口 + 43 案由/77 组合 + 同名异文稳定 ID，编译期一次性断言。

    不自嗨口径：命中 >=2 时不是直接失败，而是要求「显式绑定唯一 template 且该
    文件带稳定 asset_id」；命中 0 时 coverage 必须为 generic 或 missing。
    """
    errors: list[str] = []
    hints = cfg.get("hint_map") or {}
    dups = cfg.get("duplicate_asset_ids") or []
    rules = (cfg.get("element_coverage") or {}).get("sub_type_rules") or {}

    if not hints:
        errors.append("hint_map 不能为空")

    title_files: dict[str, list[str]] = defaultdict(list)
    by_rel = {a.rel: a for a in assets}
    reference_paths = {a.rel for a in assets if a.is_reference}
    for a in assets:
        if a.title:
            title_files[a.title].append(a.rel)
    dup_ids = {d["path"] for d in dups}

    # 1. 每条映射：路径存在、coverage 合法、命中数处置正确
    for doc, spec in sorted(hints.items()):
        tpl = spec.get("template", "")
        cov = spec.get("coverage", "")
        hint = spec.get("hint", "")
        if cov not in ("full", "generic", "missing"):
            errors.append(f"{doc}: coverage 非法 {cov!r}")
        if tpl not in by_rel:
            errors.append(f"{doc}: template 不存在 {tpl!r}")
            continue
        if tpl in reference_paths and cov == "full":
            errors.append(f"{doc}: 参考资料 {tpl!r} 被标 full，不得作为起草模板")
        n = len(title_files.get(hint, []))
        if n >= 2:
            if tpl not in dup_ids:
                errors.append(
                    f"{doc}: hint {hint!r} 命中 {n} 份，但 {tpl} 未列入 duplicate_asset_ids"
                )
        elif n == 0 and cov == "full":
            errors.append(f"{doc}: hint {hint!r} 零命中却标 full，须改 generic/missing")

    # 2. 前端每套收尾句解析出的 hint 必须与 hint_map 一致（四名一致）
    ts_path = ROOT / "frontend/subpackages/legal/src/data/templates.ts"
    ts = ts_path.read_text(encoding="utf-8")
    entries = re.findall(r"t\('([^']+)', \[", ts)
    tails = []
    for ln in ts.splitlines():
        m = re.match(r"^\s*'(.+)'\s*,?\s*$", ln.strip())
        if (
            m
            and m.group(1).endswith(("。", "！"))
            and re.search(r"起草|撰写|出具|生成|梳理|帮我|请据此", m.group(1))
        ):
            tails.append(m.group(1))
    if len(entries) != len(hints) or len(tails) != len(entries):
        errors.append(
            f"templates.ts / hint_map 数量不一致：入口 {len(entries)} / "
            f"收尾句 {len(tails)} / hint_map {len(hints)}"
        )
    else:
        if set(entries) != set(hints):
            errors.append(
                f"templates.ts 与 hint_map 的 docType 不一致："
                f"多 {sorted(set(entries) - set(hints))[:5]} / "
                f"少 {sorted(set(hints) - set(entries))[:5]}"
            )
        # 这条分支的前提就是 entries / tails 数量相等（上面不等时已记 error）。
        for doc, tail in zip(entries, tails, strict=True):
            if doc not in hints:
                continue
            m = re.search(
                r"(?:一份|一份《|出具一份|起草一份|撰写一份|生成一份|梳理一份)"
                r"([^《》。，,\s]+?)(?:[》]|。|，|$)",
                tail,
            )
            got = m.group(1) if m else ""
            if got != hints[doc]["hint"]:
                errors.append(f"{doc}: 收尾句 hint {got!r} != hint_map {hints[doc]['hint']!r}")

    # 3. 异文稳定 ID：文件存在且 asset_id 与 catalog 声明一致。
    #    全局唯一性由 scan_central 的读取边界门禁保证，此处不重复解析。
    for d in dups:
        a = by_rel.get(d["path"])
        if a is None:
            errors.append(f"异文文件不存在 {d['path']}")
            continue
        if a.asset_id != d["asset_id"]:
            errors.append(f"{d['path']}: asset_id {a.asset_id!r} != {d['asset_id']!r}")
    declared_dup_paths = {d["path"] for d in dups}
    stale_dup_ids = declared_dup_paths - set(by_rel)
    if stale_dup_ids:
        errors.append(f"duplicate_asset_ids 含已移除模板：{sorted(stale_dup_ids)}")
    if len(dups) != len(declared_dup_paths):
        errors.append("duplicate_asset_ids 含重复 path")

    # 4. 要素式：43 案由 × subType = 77 组合，规则须覆盖全部 subType
    el_path = ROOT / "frontend/subpackages/legal/src/data/element.ts"
    el = el_path.read_text(encoding="utf-8")
    cases = re.findall(r"caseType: '([^']+)', subTypes: (\w+)", el)
    combos = 0
    covered_subtypes: set[str] = set()
    for _case, var in cases:
        sts = SUB_TYPES.get(var)
        if not sts:
            errors.append(f"element.ts 未知 subTypes 常量 {var}")
            continue
        combos += len(sts)
        covered_subtypes.update(sts)
    if len(cases) != 43 or combos != 77:
        errors.append(f"要素式应为 43 案由 / 77 组合，实际 {len(cases)} / {combos}")
    missing_rules = covered_subtypes - set(rules)
    if missing_rules:
        errors.append(f"sub_type_rules 缺规则：{sorted(missing_rules)}")
    for st, rule in rules.items():
        tpl = rule.get("template", "")
        if tpl not in by_rel:
            errors.append(f"sub_type_rules[{st}] template 不存在 {tpl!r}")
        if tpl in reference_paths and rule.get("coverage") == "full":
            errors.append(f"sub_type_rules[{st}]: 参考资料 {tpl!r} 被标 full")
        if rule.get("coverage") not in ("full", "generic", "missing"):
            errors.append(f"sub_type_rules[{st}] coverage 非法")

    print(
        f"校验：hint_map {len(hints)} 套 / 异文 {len(dups)} 条 / "
        f"要素式 {len(cases)} 案由 {combos} 组合"
    )
    if errors:
        print(f"FAIL {len(errors)} 项：")
        for e in errors:
            print(f"  - {e}")
        sys.exit(1)
    print(
        f"OK 四名一致、命中唯一性、{len(dups)} 条异文稳定 ID、77 组合 coverage、"
        f"参考资料 {len(reference_paths)} 份零 full 引用均通过"
    )


def render_central_index(
    pkg: str, skill: str, cfg: dict, by_cat: dict[str, list[CentralTemplate]], cats: list[str]
) -> str:
    """渲染单个起草技能的精简索引；build 与 verify 共用，避免两处逻辑漂移。"""
    hints = cfg["hint_map"]
    rules = cfg["element_coverage"]["sub_type_rules"]
    asset_root = f"~/.prismclaw/assets/experts/{pkg}/references/templates"
    cat_set = set(cats)
    hint_rows = [
        (doc, spec) for doc, spec in hints.items() if spec["template"].split("/", 1)[0] in cat_set
    ]
    rule_rows = [
        (st, rule) for st, rule in rules.items() if rule["template"].split("/", 1)[0] in cat_set
    ]
    lines = [
        f"# {pkg} 文书模板精简索引",
        "",
        "> 由 `scripts/compile/legal_templates.py` 编译生成，请勿手工编辑。",
        f"> 模板根目录（运行时绝对路径）：`{asset_root}/`",
        "> 用 `read` 工具按 `<根目录>/<分类>/<文件名>` 读取正文；"
        "裸相对路径会落到工作区，读不到模板。",
        "> 模板目录为本包 `references/templates/`；运行时只读本目录，不跨包引用。",
        UNREVIEWED_NOTICE,
        f"> 本表只列本包 {len(cats)} 个分类下确有副本的模板；其他分类不在本包，不要按它们去 read。",
        "",
        f"## hint → 模板路径（本包可解析 {len(hint_rows)} 套传统入口）",
        "",
        "| docType | 暗示文书名 | 模板（相对根目录） | coverage |",
        "|---|---|---|---|",
    ]
    for doc, spec in hint_rows:
        lines.append(f"| {doc} | {spec['hint']} | `{spec['template']}` | {spec['coverage']} |")
    lines += [
        "",
        f"## 要素式子类型规则（本包可解析 {len(rule_rows)} 条，43 案由 / 77 组合按 coverage 兜底）",
        "",
        "| subType | 模板（相对根目录） | coverage |",
        "|---|---|---|",
    ]
    for st, rule in rule_rows:
        lines.append(f"| {st} | `{rule['template']}` | {rule['coverage']} |")
    lines += ["", "## 分组一览", ""]
    for cat in cats:
        lines.append(f"- `{cat}/` — {len(by_cat[cat])} 份")
    refs = [a for c in cats for a in by_cat[c] if a.is_reference]
    lines += ["", "## 参考资料（非起草模板）", ""]
    if refs:
        lines.append(
            f"本包 {len(refs)} 份为说明 / 速查类资料，正文无 "
            "`{{字段名}}` 占位，不得作为起草模板；仅供查阅，不要按它们生成文书。"
        )
        lines.append("")
        for a in refs:
            lines.append(f"- `{a.rel}` — {a.doc_type or '参考资料'}")
    else:
        lines.append("（本包分类下无参考资料）")
    managed_rels = {a.rel for cat in cats for a in by_cat[cat]}
    legacy = [
        item
        for item in scan_legacy(ROOT / cfg["target"]["root"] / pkg, managed_rels)
        if item.path.startswith("skills/")
    ]
    lines += ["", "## 既有自编模板（包内原有）", ""]
    if legacy:
        for a in legacy:
            lines.append(f"- `{a.path}`")
    else:
        lines.append("（无）")
    lines += [
        "",
        "## 使用约定",
        "",
        "1. 先按上表把用户说的文书映射到**唯一**模板；命中 0 或 ≥2 时按 coverage 处理，不臆造。",
        "2. 用 `read` 按根目录绝对路径读取模板正文；`{{字段名}}` 为待填要素，"
        "未知则追问，不得编造事实。",
        "3. `[VERIFY:...]` / `[CITE:...]` 原样保留；所有模板均未经执业律师按现行法条核验，"
        "成稿须附法律安全声明，不得作为定稿依据。",
        "4. 既有自编模板的 `fields` 声明与正文 `{{key}}` 占位符一一对应，按声明收集要素。",
        "5. 若同目录存在同名 `.docx`，它是原始 Word 版式母版；Markdown 用于阅读与结构核对，"
        "不要声称 Markdown 已保存右对齐、字号、分页或精确表格列宽。",
    ]
    return "\n".join(lines) + "\n"


def build_central_index(
    cfg: dict, by_cat: dict[str, list[CentralTemplate]], pkg_cats: dict[str, list[str]]
) -> None:
    """为起草技能编译 ≤2500 tok 的精简索引，供 doc_inline 确定性内联。"""
    target_root = ROOT / cfg["target"]["root"]
    for pkg, skill in DRAFTING_SKILLS.items():
        cats = pkg_cats.get(pkg, [])
        skill_dir = target_root / pkg / "skills" / skill
        if not skill_dir.is_dir():
            raise SystemExit(f"{pkg}/{skill}: 技能目录不存在，无法生成精简索引")
        ref_dir = skill_dir / "references"
        ensure_dir(ref_dir)
        text = render_central_index(pkg, skill, cfg, by_cat, cats)
        tok = _estimate_tokens(text)
        if tok > 2500:
            raise SystemExit(f"{pkg}/{skill}: 精简索引 {tok} tok 超单文件预算 2500")
        (ref_dir / "central-index.md").write_text(text, encoding="utf-8")
        print(f"  {pkg}/{skill}: central-index.md {len(text)} chars / ~{tok} tok")


def verify_central_index(
    cfg: dict,
    by_cat: dict[str, list[CentralTemplate]],
    pkg_cats: dict[str, list[str]],
    errors: list[str],
) -> None:
    """门禁：精简索引必须存在、与当前编译结果逐字一致、且不超单文件预算。"""
    target_root = ROOT / cfg["target"]["root"]
    for pkg, skill in DRAFTING_SKILLS.items():
        path = target_root / pkg / "skills" / skill / "references" / "central-index.md"
        if not path.is_file():
            errors.append(f"{pkg}/{skill}: 缺 central-index.md")
            continue
        expected = render_central_index(pkg, skill, cfg, by_cat, pkg_cats.get(pkg, []))
        text = path.read_text(encoding="utf-8")
        if text != expected:
            errors.append(f"{pkg}/{skill}: central-index.md 与编译结果不一致（须重跑编译）")
        for forbidden in ("中心库", "legal-templates", "legal-document-templates"):
            if forbidden in text:
                errors.append(f"{pkg}/{skill}: central-index.md 不应出现中心库回引 {forbidden!r}")
        tok = _estimate_tokens(expected)
        if tok > 2500:
            errors.append(f"{pkg}/{skill}: central-index.md {tok} tok 超预算 2500")


def main() -> None:
    ap = argparse.ArgumentParser(description="法律文书模板编译下发与校验")
    ap.add_argument(
        "--verify", action="store_true", help="只校验副本/hash/索引/精简索引，不写任何文件"
    )
    ap.add_argument("--verify-hints", action="store_true", help="只跑 R5 断言，不写任何文件")
    args = ap.parse_args()
    cfg = load_config()

    # 唯一读取入口：三条路径都必经，review 门禁在此执行（spec §18.2.2）。
    assets, by_cat = scan_central(ROOT / cfg["source"]["root"], set(cfg["source"]["exclude"]))

    if args.verify_hints:
        verify_hints(cfg, assets)
        return
    pkg_cats = resolve_packages(cfg, by_cat, ROOT / cfg["target"]["root"])
    if args.verify:
        verify(cfg, assets, by_cat, pkg_cats)
        return
    # 编译前先过 R5 断言：暗示语与模板不一致时不允许下发
    verify_hints(cfg, assets)
    build(cfg, assets, by_cat, pkg_cats)
    build_source_index(cfg, by_cat)
    build_central_index(cfg, by_cat, pkg_cats)


if __name__ == "__main__":
    main()
