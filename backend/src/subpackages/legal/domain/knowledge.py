"""法律知识库 — 领域模型与纯函数（无 IO、无框架依赖）。

分层规矩见 `docs/architecture/biz_domain/domain-package-template.md` §4.1：
本模块只放数据结构与纯判断，不 import FastAPI / httpx / SQLAlchemy。

## 与 MCP 返回结构的对应关系

china-law-mcp 的 `search_law` 返回（已实测）：

    {
      "summary": "...",
      "provisions": ["china/national/acts/法律/.../第585条.md", ...],
      "provision_count": 990,
      "page": {"total": 1779, "shown": 5, "offset": 0, "next_offset": 5},
      "results": [{"path": "...", "line": 78, "text": "命中行原文"}, ...],
      "caveats": [...], "left_out": ..., ...
    }

三个数字含义不同，混用会直接导致 UI 说谎：

* `page.total`    —— **命中行**总数（一行算一条）
* `provision_count` —— 命中的**条文/文件**数（去重后）
* `page.next_offset` —— 翻页游标，喂回 `offset` 参数

且 `page.total` 在 MCP 判定内容被截断时不保证精确（源码 `page_of()` 会返回
`total: None` + `total_at_least`）。所以这里如实保留 `total_may_be_lower_bound`
标志，由 UI 决定要不要显示「至少 N 条」。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

# ── 语料分类 ──────────────────────────────────────────────
# 与 domains 无关，是 china-law 语料的目录结构决定的。
# `acts_prefix` 是拼进 MCP `jurisdiction` 参数的路径前缀。

ScopeKey = Literal["laws", "cases", "legis"]


@dataclass(frozen=True)
class CorpusScope:
    """一个语料分类：UI 上的一个 tab，对应一组顶层语料目录。"""

    key: ScopeKey
    label: str
    # 该分类在语料中的顶层目录名。检索时对每个目录并行发起一次 search_law，
    # 因为一次全量检索要 69 秒，且结果会全部挤在字母序靠前的单个目录里。
    top_dirs: tuple[str, ...]


SCOPES: tuple[CorpusScope, ...] = (
    CorpusScope(
        key="laws",
        label="法律法规",
        # 覆盖 18 个法律内容目录中的 10 个。
        # 未在此列的 `data/`（元数据）、`tools/`、`visualisations/`、
        # `vulnerabilities/` 是运维目录，不是法律内容，不纳入检索。
        top_dirs=(
            "宪法",
            "法律",
            "行政法规",
            "监察法规",
            "部门规章",
            "司法解释",
            "地方",
            "党内法规",
            "规范性文件",
            "法律解释",
        ),
    ),
    CorpusScope(
        key="cases",
        label="司法案例",
        # 法律文书（检察院不起诉决定书等）与行政复议决定本质都是「个案文书」，
        # 归入本 tab。早先遗漏这两个目录，导致 243 个文件在 UI 上完全搜不到
        # （实测「法律文书」+「不起诉」有 242 条命中）。
        top_dirs=("案例", "法律文书", "行政复议决定"),
    ),
    CorpusScope(
        key="legis",
        label="立法资料",
        top_dirs=("公报", "决定", "修改和废止", "条约"),
    ),
)

SCOPES_BY_KEY: dict[str, CorpusScope] = {s.key: s for s in SCOPES}


def group_label_of_path(path: str) -> str:
    """结果分组名：取 path 第一段目录（法律 / 行政法规 / 案例 …）。

    `地方` 目录下有 31 个省，直接用「地方」当分组名会把 92 万条并成一组，
    故省/市这一级单独提出来（`地方/浙江省/...` → `地方 · 浙江省`）。
    """
    marker = "china/national/acts/"
    rest = path.split(marker, 1)[1] if marker in path else path
    parts = rest.split("/")
    if not parts:
        return "其它"
    head = parts[0]
    if head == "地方" and len(parts) > 2:
        return f"地方 · {parts[1]}"
    return head


def doc_title_of_path(path: str) -> str:
    """从 path 取一个对人类有意义的标题。

    * 条文体 `法律/民法典/第585条.md` → 取倒数第二段 `民法典`
    * 指导性案例 `案例/.../第227号-胡某某案.md` → 去掉编号前缀，取 `胡某某案`
    * 整篇体 `公报/.../01-xxx决定.md` → 去掉序号与扩展名
    * 兜底名 `全文.md` → 向上取一级目录（公报是按 `第24号` 分目录的）

    最后一条是实测踩出来的：国务院公报里大量文件名为 `全文.md`，
    直接用文件名会让一整屏结果全叫「全文」，用户无法分辨。
    """
    marker = "china/national/acts/"
    rest = path.split(marker, 1)[1] if marker in path else path
    parts = [p for p in rest.split("/") if p]
    if len(parts) >= 2 and parts[-1].startswith("第") and parts[-1].endswith("条.md"):
        return parts[-2]
    name = parts[-1] if parts else path
    if name.endswith(".md"):
        name = name[:-3]
    # 公报条目 / 指导性案例常带 `01-`、`第227号-` 前缀
    head, sep, tail = name.partition("-")
    if sep and (head.isdigit() or (head.startswith("第") and head.endswith("号"))):
        name = tail
    # `全文` / `目录` 这类泛化文件名没有辨识度，用上级目录替代
    if name in {"全文", "目录", "正文"} and len(parts) >= 2:
        return parts[-2]
    return name


def provision_label_of_path(path: str) -> str:
    """编号展示：条文体取 `第585条`，指导性案例取 `第227号`，其余空串。"""
    name = path.rsplit("/", 1)[-1]
    if name.startswith("第") and name.endswith("条.md"):
        return name[:-3]
    head, sep, _ = name.partition("-")
    if sep and head.startswith("第") and head.endswith("号"):
        return head
    return ""


# ── 引用 ────────────────────────────────────────────────
#
# MCP 的 `cite.pincite` 是给机器读的，不能直接展示给用户：
#   条文 → `第二十二条, 中华人民共和国劳动合同法, as in force on 2026-12-03`
#   案例 → `<案名>, Chinese law: 中华人民共和国宪法 (...) and 民法典, 刑法, ...`
#          实测后者长达 2,705 字符，把几十部法律名塞进「引用」栏。
#
# 这里把它解析成法律人能用的中文引用，并保留原始串供核对。

# `第二十二条, 中华人民共和国劳动合同法, as in force on 2026-12-03`
_ARTICLE_PINCITE = re.compile(
    r"^(?P<provision>.+?条),\s*(?P<law>[^,]+),\s*as in force on (?P<date>\d{4}-\d{2}-\d{2})$"
)


@dataclass(frozen=True)
class Citation:
    """规范引用。

    `text` 是可直接抄进文书的引用，`raw` 是 MCP 原始串（含英文，仅核对用）。
    """

    text: str
    as_of: str = ""
    raw: str = ""


def build_citation(
    pincite: str,
    *,
    title: str,
    provision: str,
    as_of: str = "",
) -> Citation:
    """把 MCP 的 pincite 解析成可读中文引用。

    解析失败时退回 path 推导的 `title` + `provision`，绝不再把英文机器串
    当引用展示（那正是修复前的错误做法）。
    """
    raw = (pincite or "").strip()

    # 条文体：能拿到全称（含「中华人民共和国」）和中文条号，优于 path 推导
    m = _ARTICLE_PINCITE.match(raw)
    if m:
        return Citation(
            text=f"《{m.group('law')}》{m.group('provision')}",
            as_of=m.group("date") or as_of,
            raw=raw,
        )

    # 案例体：pincite 以案名开头，后面是「Chinese law: 一长串法名」
    if "Chinese law:" in raw:
        name = raw.split(", Chinese law:", 1)[0].strip()
        if name:
            return Citation(text=name, as_of=as_of, raw=raw)

    # 兜底：用 path 推导；条文体拼成《法名》条号，其余直接用标题
    base_title = title or ""
    if provision and base_title:
        return Citation(text=f"《{base_title}》{provision}", as_of=as_of, raw=raw)
    return Citation(text=base_title or raw.split(",")[0].strip(), as_of=as_of, raw=raw)


# ── 检索任务状态 ─────────────────────────────────────────

JobStatus = Literal["queued", "running", "succeeded", "failed"]


@dataclass
class SearchHit:
    """一条命中。粒度是「命中行」，因为 MCP 就返回这个粒度。"""

    path: str
    line: int
    text: str
    # 以下由本模块从 path 推导，不是 MCP 字段
    group: str = ""
    title: str = ""
    provision: str = ""

    @classmethod
    def from_mcp(cls, raw: dict[str, Any]) -> SearchHit:
        path = str(raw.get("path") or "")
        return cls(
            path=path,
            line=int(raw.get("line") or 0),
            text=str(raw.get("text") or ""),
            group=group_label_of_path(path),
            title=doc_title_of_path(path),
            provision=provision_label_of_path(path),
        )


@dataclass
class SearchResult:
    """一次检索的完整结果。"""

    # 命中条文/文件数（各目录 provision_count 之和）
    provision_count: int | None = None
    # 命中行总数；total_exact=False 时这是下限
    total: int | None = None
    total_exact: bool = True
    # 下一次翻页要传的 offset；None 表示没有下一页
    next_offset: int | None = None
    hits: list[SearchHit] = field(default_factory=list)
    # 命中超过单次上限、已截断的目录；UI 必须提示，不能假装结果完整
    truncated_dirs: list[str] = field(default_factory=list)
    # 检索失败的目录
    failed_dirs: list[str] = field(default_factory=list)
    # 每个目录的命中行数（含未取回的部分），用于告诉用户「这组还有多少没显示」
    dir_totals: dict[str, int] = field(default_factory=dict)


def dedupe_hits(hits: list[SearchHit]) -> list[SearchHit]:
    """按 (path, line, text) 去重，保留首次出现。

    实测 MCP 会对同一个 `path:line` 返回两条记录（同一行匹配到多个关键词
    或跨区块重复收录）。不去重会导致：结果条数虚高、React 列表 key 冲突、
    用户在同一分组里看到两条一模一样的条目。

    放在数据层做而不是靠前端索引 key 掩盖：索引 key 只解决渲染告警，
    结果条数与「命中数」仍然虚高，是真实的数据错误。
    """
    seen: set[tuple[str, int, str]] = set()
    out: list[SearchHit] = []
    for h in hits:
        k = (h.path, h.line, h.text)
        if k in seen:
            continue
        seen.add(k)
        out.append(h)
    return out


def parse_search_result(payload: dict[str, Any]) -> SearchResult:
    """把 MCP 的 structuredContent 转成域内 SearchResult。

    不做截断、不做「取前 N 条」——MCP 给多少就是多少，
    翻页游标由 `next_offset` 带出。这是刻意的：本地截断会静默丢数据。
    """
    page = payload.get("page") or {}
    raw_total = page.get("total")
    total_at_least = page.get("total_at_least")

    hits = [SearchHit.from_mcp(r) for r in (payload.get("results") or []) if isinstance(r, dict)]
    hits = dedupe_hits(hits)

    # MCP 在 cut/unread 情况下给 total=None + total_at_least，此时 total 只是下限
    total_exact = True
    total: int | None
    if raw_total is None and total_at_least is not None:
        total = int(total_at_least)
        total_exact = False
    elif raw_total is None:
        total = None
        total_exact = False
    else:
        total = int(raw_total)

    return SearchResult(
        provision_count=(
            int(payload["provision_count"]) if payload.get("provision_count") is not None else None
        ),
        total=total,
        total_exact=total_exact,
        next_offset=(int(page["next_offset"]) if page.get("next_offset") is not None else None),
        hits=hits,
    )
