"""把 `Store` 包装成 vendor 要求的 `search_index` 对象。

契约见 vendor `mcp_server.py:153-204`。这里实现 `counts` / `paths` / `lines`；
vendor 对未定义的方法（`ranked` / `candidates` / `paths_many` / `top_files`）
用 getattr 探测，缺失即自动降级。

**任何异常都必须吞掉并返回 None**：vendor 的 `index_counts` / `index_paths`
虽然也包了 try/except，但索引层自己兜底更安全——索引坏了绝不能让检索挂掉，
只是退回 git grep 的慢路径。

## 子目录检索（scope）

vendor 只在 `scoped(corpus, scope) == ''`（scope 正好是 corpus 根）时才问索引。
业务层按 tab 分目录检索时传的是 `china/national/acts/地方` 这种子目录，
vendor 会判定「scope 在 corpus 内部」而跳过索引，退回全量 grep（实测 13.9s）。

`scope` 属性让索引自己记住当前检索的子目录前缀：业务层在发起检索前设置，
`counts` / `paths` 据此加 `path LIKE '地方/%'` 过滤。这样分目录检索也能走索引
（实测 1-2ms）。

## 查询表达能力

| 查询形态 | 索引表达式 | 说明 |
| --- | --- | --- |
| 单字「法」 | `uni:"法"` | 走 unigram 列 |
| 两字「合同」 | `bg:"合 同"` | phrase，要求位置连续 |
| 多字「违约金」 | `bg:"违 约 约金 金"` 形态 | 连续 phrase |
| 多词「合同 成立」 | `bg:"合 同" AND bg:"成 立"` | 段间 AND |
| 带标点「违约金，利息」 | `bg:"违 约…" AND bg:"利 息"` | 按标点分段 |
| 全空白 | `None` | 调用方拒绝 |

返回 `None` 的唯一情况是查询无法表达（全空白）。早期单字查询返回 `None`
会让 vendor 退回全量 git grep——实测 31 秒且因 `SCAN_SECONDS=30` 返回 0 条，
看起来像「查无此词」。unigram 列解决了这个问题。

**线程安全**：vendor 用单 worker 线程应答所有 `tools/call`（实测两个并发请求
串行执行），所以 `scope` 不会跨请求串味。若将来 vendor 改成多 worker，这里
需要改成按请求传递（vendor 契约不支持，届时要改 vendor）。
"""

from __future__ import annotations

import logging
from pathlib import Path

from .store import Store

logger = logging.getLogger(__name__)

# 当前索引只覆盖这一个语料。manifest.json 里 china 只有它一个 corpus
# （`地方` / `法律` / `行政法规` 都是它内部的子文件夹，不是独立 corpus）。
CORPUS = "china/national/acts"


class LawIndex:
    """vendor `search_index` 钩子的实现。"""

    def __init__(self, db_path: Path) -> None:
        self._store = Store(db_path, read_only=True)
        # 当前检索的子目录前缀（corpus 内相对路径，如 `地方/`）。
        # None 表示整个 corpus。由业务层在检索前设置。
        self.scope: str | None = None

    def set_scope(self, jurisdiction: str | None) -> None:
        """设置当前检索范围。

        `jurisdiction` 是 MCP 的完整路径（`china/national/acts/地方`）。
        转成 corpus 内相对前缀（`地方/`）；等于 corpus 根或为空时置 None。
        """
        if not jurisdiction:
            self.scope = None
            return
        prefix = f"{CORPUS}/"
        if jurisdiction == CORPUS or jurisdiction == CORPUS + "/":
            self.scope = None
        elif jurisdiction.startswith(prefix):
            rest = jurisdiction[len(prefix) :].strip("/")
            self.scope = f"{rest}/" if rest else None
        else:
            # 不是本 corpus 的范围，索引不参与
            self.scope = None

    def head_matches(self, sha: str) -> bool:
        """Whether this snapshot was built at the corpus's current HEAD."""
        try:
            return self._store.get_state("head") == sha
        except Exception:  # noqa: BLE001
            return False

    def candidate_count(self, query: str, *, prefix: str | None = None) -> int | None:
        try:
            return self._store.count(query, prefix=prefix)
        except Exception:  # noqa: BLE001
            logger.warning("law index candidate_count failed query=%r", query, exc_info=True)
            return None

    def candidate_paths(
        self, query: str, limit: int, *, prefix: str | None = None
    ) -> list[str] | None:
        """One search word's candidate files for ``find_provision``.

        ``prefix`` is the active corpus-relative scope (``法律/…``); when it is
        omitted the request's current scope is used.  Fail open to the
        vendor's original grep, as all index hooks do.
        """
        if prefix is None:
            prefix = self.scope
        try:
            return self._store.candidate_paths(query, limit, prefix=prefix)
        except Exception:  # noqa: BLE001
            logger.warning("law index candidate_paths failed query=%r", query, exc_info=True)
            return None

    def counts(self, query: str, corpora: list[str], case_law: bool) -> dict[str, int] | None:
        """{corpus: 命中文件数}。

        不在索引内的 corpus 直接不返回，vendor 会对它走 git grep。
        `case_law` 参数当前忽略：索引只覆盖成文法。
        """
        if CORPUS not in corpora:
            return None
        try:
            n = self._store.count(query, prefix=self.scope)
        except Exception:  # noqa: BLE001 — 索引坏了不能让检索挂掉
            logger.warning("law index counts failed query=%r", query, exc_info=True)
            return None
        if n is None:
            return None  # 查询无法表达（全空白等），交给 git grep
        return {CORPUS: n}

    def paths(self, query: str, corpus: str, after: str | None, size: int) -> list[str] | None:
        """corpus 内相对路径，UTF-8 字节升序，after 之后最多 size 个。"""
        if corpus != CORPUS:
            return None
        try:
            return self._store.paths(query, after, size, prefix=self.scope)
        except Exception:  # noqa: BLE001
            logger.warning("law index paths failed query=%r", query, exc_info=True)
            return None

    def lines(
        self, query: str, corpus: str, rev: str, names: list[str], most: int | None = None
    ) -> dict[str, list[tuple[int, str]]] | None:
        """给定候选文件，直接返回命中行，省掉 vendor 对这些文件的 git grep。

        契约见 vendor `mcp_server.py:173-177`：`{name: [(行号, 原文), ...]}`，
        行号升序，文件可以没有命中。返回 None 时 vendor 会 grep 这些文件。

        实测：100 个候选文件读原文取行 103ms，比 git grep 快一个量级。
        """
        if corpus != CORPUS:
            return None
        try:
            return self._store.lines(query, names, most)
        except Exception:  # noqa: BLE001
            logger.warning("law index lines failed query=%r", query, exc_info=True)
            return None
