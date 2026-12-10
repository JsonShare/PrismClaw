"""Reference integrity for shipped expert Markdown and local scripts.

Only verifies explicit relative-path script references (``scripts/xxx.py``);
does not scan backtick skill names and excludes ``.agents/skills/...`` external
platform conventions. ``BASELINE`` entries are explicit script exemptions.

Explicit ``mcp__<server>__<tool>`` references are scanned in every Markdown
file. Absence from ``TOOL_BASELINE`` is an error; this is intentionally not a
server-wide wildcard. Optional entries are historical/documentation contracts,
not proof that a connector or tool exists: their deployment owner must verify
them before enabling calls.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[3]
EXPERTS_ROOT = BACKEND_ROOT / ".prismclaw" / "experts"

BASELINE: set[tuple[str, str]] = set()

OPTIONAL_UNVERIFIED = "explicit-optional-unverified"
UNCONFIGURED_FORBIDDEN = "unconfigured-forbidden-as-callable"
AUDIT_ONLY_MARKERS = ("未接入", "不得调用", "不能调用", "禁止调用", "不可调用")


@dataclass(frozen=True)
class ToolBaselineEntry:
    owner: str
    status: str


def _tool_group(
    server: str,
    tools: tuple[str, ...],
    *,
    owner: str,
    status: str,
) -> dict[str, ToolBaselineEntry]:
    return {
        f"mcp__{server}__{tool}": ToolBaselineEntry(owner=owner, status=status)
        for tool in tools
    }


# These are exact historical/documentation names, not a live tool catalog.
# OPTIONAL_UNVERIFIED means the package owner and deploying operator must verify
# the upstream server/tool before enabling it; it permits conditional setup or
# usage documentation only. UNCONFIGURED_FORBIDDEN permits audit-only warnings.
TOOL_BASELINE: dict[str, ToolBaselineEntry] = {
    **_tool_group(
        "arxiv-mcp-server",
        ("search_papers", "download_paper", "read_paper"),
        owner="literature-review-med",
        status=OPTIONAL_UNVERIFIED,
    ),
    **_tool_group(
        "pubmed-mcp-server",
        ("pubmed_search_articles",),
        owner="literature-review-med",
        status=OPTIONAL_UNVERIFIED,
    ),
    **_tool_group(
        "zotero",
        ("zotero_search_items", "zotero_get_item_fulltext"),
        owner="literature-review-med",
        status=OPTIONAL_UNVERIFIED,
    ),
    **_tool_group(
        "firecrawl",
        ("firecrawl_search",),
        owner="psych-counseling / wellness-med (historical HEAD references)",
        status=OPTIONAL_UNVERIFIED,
    ),
    **_tool_group(
        "ElevenLabs",
        ("text_to_speech", "speech_to_text"),
        owner="wellness-med (historical HEAD references)",
        status=OPTIONAL_UNVERIFIED,
    ),
    **{
        name: ToolBaselineEntry(
            owner="employment-law; optional Yuandian connector, deployment verification required",
            status=OPTIONAL_UNVERIFIED,
        )
        for name in (
            "yuandian_rh_ft_search",
            "yuandian_law_vector_search",
            "yuandian_rh_qwal_search",
            "yuandian_rh_ptal_search",
            "yuandian_rh_ft_detail",
        )
    },
    **_tool_group(
        "chineselaw",
        (
            "company_info_by_name",
            "enterprise_executed_person",
            "enterprise_serious_illegal",
            "enterprise_writ_agg",
            "enterprise_executions",
            "authoritative_case_search",
            "ordinary_case_search",
            "law_vector_search",
            "clause_keyword_search",
        ),
        owner="legal shared mirrors; china-law-mcp does not provide these tools",
        status=UNCONFIGURED_FORBIDDEN,
    ),
}

_MCP_REF_RE = re.compile(
    r"mcp__[A-Za-z0-9_*.-]+__[A-Za-z0-9_*.-]+"
)
_YUANDIAN_REF_RE = re.compile(
    r"mcp__yuandian__[A-Za-z0-9_*.-]+|yuandian:[A-Za-z0-9_*.-]+|yuandian_[A-Za-z0-9_*]+"
)
_KNOWN_TOOL_SERVERS = {"china-law-mcp"}
_SERVER_TOOLS_RE = re.compile(
    r"`(?P<server>[a-z0-9][a-z0-9_-]{2,})`\s*的\s*"
    r"(?P<names>`[A-Za-z0-9_*.-]+`(?:\s*(?:/|、|,|，|和|与|及|以及|还有)\s*`[A-Za-z0-9_*.-]+`)*)"
)
_TOOL_DIRECTIVE_RE = re.compile(r"使用|调用|通过|利用|运行|执行")
_CLAUSE_BOUNDARY_RE = re.compile(
    r"[。！？!?；;\n，,]|但|而要|而应|应当调用|应调用|请调用|必须调用|即使|尽管"
)
_AUDIT_END_RE = re.compile(r"[。！？!?\n]")
_DIRECT_AUDIT_STATUS_RE = re.compile(
    r"^\s*[：:，,。；;*`]*\s*"
    r"(?:(?:当前|目前|同样|也|均|已|所属企业连接器)\s*)*"
    r"(?:未接入|未配置|不可用|禁止调用|不得调用|不能调用|不可调用)"
)

# SDD 原稿的负向后顾写法排除不了 `.agents/skills/<skill>/scripts/...`（技能名隔在
# 中间），改为匹配完整路径后显式过滤外部平台约定。
_REF_RE = re.compile(r"(?:\.agents/skills/[A-Za-z0-9_-]+/)?scripts/[A-Za-z0-9_./-]+\.py")


def _references(skill_md: Path) -> set[str]:
    return {m for m in _REF_RE.findall(skill_md.read_text(encoding="utf-8"))
            if not m.startswith(".agents/")}


def test_local_script_references_exist() -> None:
    offenders: list[str] = []
    for skill_md in sorted(EXPERTS_ROOT.glob("*/skills/*/SKILL.md")):
        pkg, skill = skill_md.parts[-4], skill_md.parts[-2]  # experts/<pkg>/skills/<skill>/SKILL.md
        if (pkg, skill) in BASELINE:
            continue
        package_root = EXPERTS_ROOT / pkg
        for ref in _references(skill_md):
            # 技能私有脚本相对 SKILL.md；多技能共享脚本可放在包根 scripts/。
            if not (skill_md.parent / ref).exists() and not (package_root / ref).exists():
                offenders.append(f"{skill_md.relative_to(EXPERTS_ROOT)}: missing {ref}")
    assert not offenders, "dangling script references:\n" + "\n".join(offenders)


def test_inline_skill_markdown_references_resolve() -> None:
    from prismclaw.engine.execution.skills.doc_inline import (
        _reference_targets,
        _resolve_reference,
    )

    offenders: list[str] = []
    for skill_md in sorted(EXPERTS_ROOT.glob("*/skills/*/SKILL.md")):
        for ref in _reference_targets(skill_md.read_text(encoding="utf-8")):
            if "*" in ref:
                continue
            _path, error = _resolve_reference(skill_md.parent, ref)
            if error:
                offenders.append(
                    f"{skill_md.relative_to(EXPERTS_ROOT)}: {ref} ({error})"
                )
    assert not offenders, "unresolvable inline skill references:\n" + "\n".join(offenders)


def _markdown_files(root: Path) -> list[Path]:
    return sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and path.suffix.lower() in {".md", ".markdown"}
    )


def _llm_tool_name(reference: str) -> str:
    return reference.removeprefix("mcp__").replace("__", ":", 1)


@dataclass(frozen=True)
class _ToolReference:
    name: str
    clause: str
    audit_only: bool


def _clause_bounds(text: str, start: int, end: int) -> tuple[int, int]:
    boundaries = list(_CLAUSE_BOUNDARY_RE.finditer(text))
    left = max((match.end() for match in boundaries if match.end() <= start), default=0)
    right = min((match.start() for match in boundaries if match.start() >= end), default=len(text))
    return left, right


def _audit_only_at(text: str, start: int, end: int) -> tuple[bool, str]:
    left, right = _clause_bounds(text, start, end)
    clause = text[left:right]
    # 只接受工具名之后的固定状态声明，不根据“不要/不得/即使/但是”等词
    # 推断中文谓语关系。审计文档统一写成 `tool`：未接入，禁止调用。
    audit_right = min(
        (match.start() for match in _AUDIT_END_RE.finditer(text, end)),
        default=len(text),
    )
    suffix = text[end:audit_right]
    status = _DIRECT_AUDIT_STATUS_RE.match(suffix)
    if status is None:
        return False, clause
    remainder = suffix[status.end() :]
    if re.search(
        r"也调用|也使用|仍|但|却|直接调用|立即调用|应调用|应当调用|必须调用|可以调用",
        remainder,
    ):
        return False, clause
    return True, clause


def _tool_references(line: str) -> list[_ToolReference]:
    references: list[_ToolReference] = []
    for pattern in (_MCP_REF_RE, _YUANDIAN_REF_RE):
        for match in pattern.finditer(line):
            audit_only, clause = _audit_only_at(line, match.start(), match.end())
            references.append(_ToolReference(match.group(0), clause, audit_only))
    for match in _SERVER_TOOLS_RE.finditer(line):
        server = match.group("server")
        if server not in _KNOWN_TOOL_SERVERS:
            continue
        names = list(re.finditer(r"`([A-Za-z0-9_*.-]+)`", match.group("names")))
        left, _ = _clause_bounds(line, match.start(), match.end())
        if len(names) == 1 and not _TOOL_DIRECTIVE_RE.search(line[left : match.start()]):
            continue
        if "*" in match.group("names"):
            raise AssertionError(f"wildcard tool grant: {match.group('names')}")
        for name_match in names:
            absolute_start = match.start("names") + name_match.start(0)
            absolute_end = match.start("names") + name_match.end(0)
            audit_only, clause = _audit_only_at(line, absolute_start, absolute_end)
            references.append(
                _ToolReference(
                    f"mcp__{server}__{name_match.group(1)}", clause, audit_only
                )
            )
    return references


def _source_registered_tools() -> set[str]:
    """从仓库内连接器声明生成源码目录，不代表在线服务已连接。"""
    root = BACKEND_ROOT.parent / "mcp_servers" / "china-law-mcp"
    vendor = root / "vendor" / "global-law" / "tools" / "mcp_server.py"
    tree = ast.parse(vendor.read_text(encoding="utf-8"))
    tools: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "TOOLS" for target in node.targets
        ):
            if not isinstance(node.value, (ast.List, ast.Tuple)):
                continue
            for row in node.value.elts:
                if (
                    isinstance(row, ast.Tuple)
                    and row.elts
                    and isinstance(row.elts[0], ast.Constant)
                    and isinstance(row.elts[0].value, str)
                ):
                    tools.add(f"china-law-mcp:{row.elts[0].value}")
    router = root / "src" / "china_law_mcp" / "citation_router.py"
    router_text = router.read_text(encoding="utf-8")
    if '"resolve_citation"' in router_text:
        tools.add("china-law-mcp:resolve_citation")
    return tools


def _validate_tool_references(root: Path, registered_tools: set[str] | None = None) -> None:
    registered = _source_registered_tools() if registered_tools is None else registered_tools
    offenders: list[str] = []
    for markdown in _markdown_files(root):
        for line_number, line in enumerate(markdown.read_text(encoding="utf-8").splitlines(), 1):
            for reference in _tool_references(line):
                location = f"{markdown}:{line_number}"
                name = reference.name
                entry = TOOL_BASELINE.get(name)
                if "*" in name:
                    offenders.append(
                        f"{location}: wildcard tool grant {name}; "
                        "declare each required tool explicitly"
                    )
                    continue
                if _llm_tool_name(name) in registered:
                    continue
                if entry is None:
                    offenders.append(f"{location}: unregistered {name}")
                elif entry.status == UNCONFIGURED_FORBIDDEN and not reference.audit_only:
                    offenders.append(
                        f"{location}: {name} is audit-only; owner={entry.owner}; "
                        f"clause={reference.clause.strip()!r}"
                    )
    assert not offenders, "invalid MCP tool references:\n" + "\n".join(offenders)


def test_registered_tool_catalog_satisfies_reference_check(tmp_path: Path) -> None:
    (tmp_path / "current.md").write_text(
        "Use mcp__china-law-mcp__find_provision for ordinary search.\n",
        encoding="utf-8",
    )

    _validate_tool_references(
        tmp_path, registered_tools={"china-law-mcp:find_provision"}
    )


def test_all_expert_markdown_mcp_references_are_baselined() -> None:
    _validate_tool_references(EXPERTS_ROOT)


def test_tool_reference_scanner_rejects_unregistered_reference(tmp_path: Path) -> None:
    (tmp_path / "unknown.md").write_text(
        "Call mcp__unknown__foo for this task.\n", encoding="utf-8"
    )

    with pytest.raises(AssertionError, match="mcp__unknown__foo"):
        _validate_tool_references(tmp_path)


def test_optional_and_audit_only_references_are_distinct(tmp_path: Path) -> None:
    (tmp_path / "known.md").write_text(
        "Optional only after deployment verification: "
        "mcp__arxiv-mcp-server__search_papers\n"
        "mcp__chineselaw__company_info_by_name 未接入，不得调用或伪造返回。\n",
        encoding="utf-8",
    )

    _validate_tool_references(tmp_path)


def test_scanner_rejects_callable_unconfigured_reference(tmp_path: Path) -> None:
    (tmp_path / "callable.md").write_text(
        "调用 mcp__chineselaw__company_info_by_name 查询企业信息。\n",
        encoding="utf-8",
    )

    with pytest.raises(AssertionError, match="company_info_by_name is audit-only"):
        _validate_tool_references(tmp_path)


def test_nearby_negation_does_not_excuse_affirmative_call(tmp_path: Path) -> None:
    (tmp_path / "mixed.md").write_text(
        "不要只做文本审查，应调用 mcp__chineselaw__company_info_by_name 核查。\n",
        encoding="utf-8",
    )

    with pytest.raises(AssertionError, match="company_info_by_name is audit-only"):
        _validate_tool_references(tmp_path)


@pytest.mark.parametrize(
    "sentence",
    [
        "不要只做文本审查而要调用 mcp__chineselaw__company_info_by_name 核查。",
        "即使 mcp__chineselaw__company_info_by_name 未接入也调用它查询。",
        "虽然 mcp__chineselaw__company_info_by_name 未接入，但仍应调用它。",
    ],
)
def test_concessive_or_adversative_positive_call_is_not_audit_only(
    tmp_path: Path, sentence: str
) -> None:
    (tmp_path / "positive.md").write_text(sentence, encoding="utf-8")
    with pytest.raises(AssertionError):
        _validate_tool_references(tmp_path)


@pytest.mark.parametrize(
    "sentence",
    [
        "使用 `china-law-mcp` 的 `definitely_not_a_tool`。",
        "使用 `china-law-mcp` 的 `search_law` 和 `definitely_not_a_tool`。",
        "使用 `china-law-mcp` 的 `search_law` 以及 `definitely_not_a_tool`。",
    ],
)
def test_server_context_single_and_conjoined_names_are_checked(
    tmp_path: Path, sentence: str
) -> None:
    (tmp_path / "tools.md").write_text(sentence, encoding="utf-8")
    with pytest.raises(AssertionError, match="definitely_not_a_tool"):
        _validate_tool_references(
            tmp_path, registered_tools={"china-law-mcp:search_law"}
        )


def test_contract_scan_rejects_every_yuandian_tool_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = tmp_path / "contract-law" / "skills" / "nda-review"
    package.mkdir(parents=True)
    (package / "probe.md").write_text(
        "调用 yuandian_rh_ft_search 检索。\n", encoding="utf-8"
    )
    with pytest.raises(AssertionError, match="yuandian_rh_ft_search"):
        test_contract_review_has_no_legacy_yuandian_tool_contracts(tmp_path)


def test_scanner_rejects_repeated_positive_invocation(tmp_path: Path) -> None:
    (tmp_path / "repeat.md").write_text(
        "不要调用 mcp__chineselaw__company_info_by_name，"
        "但应调用 mcp__chineselaw__company_info_by_name 核查。\n",
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="company_info_by_name is audit-only"):
        _validate_tool_references(tmp_path)


@pytest.mark.parametrize(
    "reference",
    [
        "mcp__unknown__*",
        "mcp__*__foo",
        "mcp__unknown_server__*",
        "yuandian:*",
        "yuandian_rh_*",
        "yuandian_law_*",
    ],
)
def test_scanner_rejects_every_wildcard_grant(
    tmp_path: Path, reference: str
) -> None:
    (tmp_path / "wildcard.md").write_text(
        f"授予 {reference} 全部权限。\n", encoding="utf-8"
    )
    with pytest.raises(AssertionError, match="wildcard tool grant"):
        _validate_tool_references(tmp_path)


def test_server_context_tool_names_use_same_registration(tmp_path: Path) -> None:
    (tmp_path / "known.md").write_text(
        "使用 `china-law-mcp` 的 `search_law` / `resolve_citation` / `read_law`。\n",
        encoding="utf-8",
    )
    registered = {
        "china-law-mcp:search_law",
        "china-law-mcp:resolve_citation",
        "china-law-mcp:read_law",
    }
    _validate_tool_references(tmp_path, registered_tools=registered)
    # 三个名称必须全部登记；只登记其中一个不能让整组通过。
    with pytest.raises(AssertionError, match="mcp__china-law-mcp__resolve_citation"):
        _validate_tool_references(
            tmp_path,
            registered_tools={
                "china-law-mcp:search_law",
                "china-law-mcp:read_law",
            },
        )

    (tmp_path / "known.md").unlink()
    (tmp_path / "unknown.md").write_text(
        "使用 `china-law-mcp` 的 `search_law` / `definitely_not_a_tool`。\n",
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="definitely_not_a_tool"):
        _validate_tool_references(
            tmp_path, registered_tools={"china-law-mcp:search_law"}
        )


def test_source_catalog_covers_documented_china_law_tools() -> None:
    tools = _source_registered_tools()
    assert {
        "china-law-mcp:search_law",
        "china-law-mcp:resolve_citation",
        "china-law-mcp:read_law",
        "china-law-mcp:find_provision",
    } <= tools


def test_contract_review_has_no_legacy_yuandian_tool_contracts(
    root: Path = EXPERTS_ROOT,
) -> None:
    """合同审查入口、playbook 与子代理不保留旧工具全名或通配权限。"""
    offenders: list[str] = []
    skill_names = {
        "vendor-agreement-review",
        "nda-review",
        "saas-msa-review",
        "commercial-review-workflow",
        "contract-law-playbook",
        "corporate-law-playbook",
    }
    for pkg in ("contract-law", "legal-team", "ma-transaction-law"):
        for skill_md in _markdown_files(root / pkg):
            if pkg != "contract-law" and not any(name in skill_md.parts for name in skill_names):
                continue
            for line_number, line in enumerate(
                skill_md.read_text(encoding="utf-8").splitlines(), 1
            ):
                is_contract_core = pkg == "contract-law" or any(
                    name in skill_md.parts
                    for name in skill_names - {"corporate-law-playbook"}
                )
                for reference in _MCP_REF_RE.findall(line):
                    audit_only = any(
                        item.name == reference and item.audit_only
                        for item in _tool_references(line)
                    )
                    if reference.startswith("mcp__chineselaw__") and (
                        is_contract_core or not audit_only
                    ):
                        offenders.append(
                            f"{skill_md.relative_to(root)}:{line_number}: {reference}"
                        )
                for reference in _YUANDIAN_REF_RE.findall(line):
                    offenders.append(
                        f"{skill_md.relative_to(root)}:{line_number}: {reference}"
                    )
    assert not offenders, "legacy Yuandian tool contracts:\n" + "\n".join(offenders)
