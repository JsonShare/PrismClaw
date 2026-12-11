"""SQLite FTS5 索引的建库、查询与增量更新。

## 为什么是「FTS5 + 普通表」而不是单张 FTS5 表

`content=''` 的 contentless 表**取不回任何列值**（实测 `SELECT path` 返回
`None`）。所以 path 必须放在普通表里，用 rowid 与 FTS5 表关联。

## 为什么 contentless_delete=1

增量更新要能删除旧版本条目。不开这个选项，contentless 表无法 DELETE。

## 为什么 path 用 BINARY collation

vendor 的 `_index_paths_checked`（mcp_server.py:588）逐条校验
`p.encode('utf-8') > after.encode('utf-8')`。SQLite 默认的 BINARY collation
与 UTF-8 字节序一致（已实测验证），所以 `ORDER BY path` 直接满足契约。
**不能用 `COLLATE NOCASE`**，那会破坏字节序。

## schema 版本

`state` 表的 `schema` 键记录建库时的列布局。旧索引（只有 `bg` 列）的
`fts` 虚拟表**无法 ALTER 加列**，必须重建——`_ensure_schema()` 检测到
版本不符时直接报错并提示 `--rebuild`，绝不悄悄产出半对的索引。
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
import time
from collections import OrderedDict
from pathlib import Path

from .tokenizer import _SEG, _grams, bigrams, query_expr, unigrams

logger = logging.getLogger("china_law_mcp.index.store")

# 含分隔符查询的验证时间上限（秒）。超时则整体放弃，交回 vendor 走 git grep。
#
# 为什么是「整体放弃」而不是「返回已确认部分」：`count` 与 `paths` 是两次
# 独立调用，若一个截断一个不截断，vendor 会拿到不一致的数字（count 少、
# paths 多），分页直接错乱。宁可慢（vendor grep）也不能给出自相矛盾的答案。
#
# 10s 的依据：实测 `合同 成立` 6,918 个候选只需 2.7s，正常查询远低于此；
# 超过 10s 说明候选爆炸（查询过泛），此类查询本身没有检索价值。
PHRASE_VERIFY_SECONDS = 10.0

# `_match_phrase` 的结果缓存容量。vendor 一次查询会调 count/paths/lines
# 三次，缓存让后两次直接命中（2.7s × 1 而不是 × 3）。
_PHRASE_CACHE_SIZE = 8

# vendor `loose_pattern`（mcp_server.py:6416）会把这些字符展开成多种排版
# 变体（弯引号/直引号、长短破折号）。我们的正则不复刻这套展开，遇到就直接
# 交回 vendor，避免「看起来匹配但实际漏了变体形式」。
_VENDOR_VARIANTS = frozenset(
    "\"'"
    "\u2018\u2019\u201c\u201d"  # 弯单/双引号
    "\u2010\u2011\u2012\u2013\u2014\u2015"  # 各种破折号
    "-"  # 半角连字符
)

# 当前 schema 版本。1 = 只有 bg 列；2 = bg + uni（单字查询）。
SCHEMA_VERSION = "2"

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    id   INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE
);
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(
    bg,
    uni,
    content='',
    contentless_delete=1,
    tokenize='unicode61'
);
CREATE TABLE IF NOT EXISTS state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def _and_expr(query: str) -> str | None:
    """含分隔符的 query → 各段都必须出现的 FTS5 AND 表达式（仅用于预筛）。

    **这不是最终语义**，只是拿超集。真正的语义由 `_phrase_pattern` 验证。

        '合同 成立'  →  bg:"合 同" AND bg:"成 立"
        '法 合同'    →  uni:"法" AND bg:"合 同"
    """
    segs = [s for s in _SEG.split(query) if s]
    if not segs:
        return None
    parts: list[str] = []
    for seg in segs:
        if len(seg) == 1:
            parts.append(f'uni:"{seg}"')
        else:
            parts.append('bg:"' + " ".join(_grams(seg)) + '"')
    return " AND ".join(parts)


def _phrase_pattern(query: str) -> re.Pattern | None:
    """整串连续匹配的正则；无法安全复刻 vendor 语义时返回 None。

    与 vendor 的 `loose_pattern`（mcp_server.py:6416-6426）对齐的部分：

    * 连续空白折叠成一个空格，且每个空格匹配「一个或多个空白」
      （vendor: `re.sub(r'\\s+', ' ', text)` + VARIANTS 里空格 → ` +`）
    * 其余字符按字面匹配

    **不对齐的部分**：vendor 把引号、破折号展开成多种排版变体
    （`VARIANTS`），把罗马尼亚字母展开成带/不带变音符的形式
    （`LETTER_FORMS`）。中文语料里这些几乎不出现，但一旦出现就会漏匹配。
    所以含这些字符时返回 None，交回 vendor，宁慢不错。

    返回 None 的另一种情况：查询为空，或**不含任何分隔符**（那种情况
    `query_expr` 已经能精确表达，不该走验证路径）。
    """
    text = query.strip()
    if not text:
        return None
    if not _SEG.search(text):
        return None  # 无分隔符，应由 query_expr 的 phrase 精确处理
    if any(ch in _VENDOR_VARIANTS for ch in text):
        return None  # vendor 会展开排版变体，我们不复刻
    parts = [re.escape(seg) for seg in text.split()]
    return re.compile(r"\s+".join(parts))


def _any_line_matches(pattern: re.Pattern, text: str) -> bool:
    """任一行匹配该正则。**绝不跨行。**

    ## 为什么必须逐行

    vendor 的检索底层是 `git grep`，它**逐行匹配**：一行内的文本才参与匹配，
    换行符本身不在任何一行里。

    早期版本直接 `pattern.search(text)` 扫全文，于是 `合同\\s+约定` 会匹配
    表格里被换行拆开的「合同\\n\\n约定」：

        对勘察、设计单位处合同
        （空行）
        约定的勘察费、设计费

    git grep 不命中，索引却命中——实测 `合同 约定` 索引 5 个、git grep 3 个，
    多出的 2 个全是这种跨行。

    更糟的是自相矛盾：`lines()` 本来就逐行扫，对这 2 个文件返回 0 行，
    于是 `counts` 说 5 个文件、`lines` 给 0 行——用户看到 5 条命中、点开全空。

    逐行比对还会自然处理 `\\r\\n`：`splitlines()` 已在行尾切掉 `\\r`。
    """
    return any(pattern.search(line) for line in text.splitlines())


class Store:
    """一个语料的全文索引。

    线程安全：`check_same_thread=False` + 单连接。vendor 的检索在单 worker
    线程里跑，构建在另一个进程里跑，两者不会同时写同一个库（WAL 模式下
    读写可并发）。
    """

    def __init__(self, db_path: Path, repo: Path | None = None, *, read_only: bool = False) -> None:
        self.db_path = db_path
        # 语料仓库路径：`lines()` 需要读原文。默认由 db 路径推导
        # （`<语料根>/../law-fts/law-fts.db` → `<语料根>`）。
        self._repo = repo or (db_path.parent.parent / "china-law")
        if read_only:
            # 只读 bind mount 下 SQLite 无法创建 -shm/-wal：实测没有这两个文件时
            # 默认连接与 mode=ro 都报 "unable to open database file"，只有
            # immutable=1 能按静态快照直接读主库。代价是忽略未 checkpoint 的
            # WAL——索引是离线构建完成的静态产物，语义上正是快照。
            self.con = sqlite3.connect(
                f"file:{db_path}?immutable=1", uri=True, check_same_thread=False
            )
            self._ensure_schema(read_only=True)
        else:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            self.con = sqlite3.connect(db_path, check_same_thread=False)
            self.con.execute("PRAGMA journal_mode=WAL")
            self.con.execute("PRAGMA synchronous=NORMAL")
            self.con.executescript(SCHEMA)
            self._ensure_schema()
        # 含分隔符查询的验证结果缓存，见 `_match_phrase`。
        # OrderedDict 用于 LRU（vendor 一次查询连调三次，命中即省 2.7s × 2）。
        self._phrase_cache: OrderedDict[tuple[str, str | None], list[str]] = OrderedDict()

    def _ensure_schema(self, *, read_only: bool = False) -> None:
        """校验列布局版本，拒绝在旧索引上继续读写。

        旧索引（schema 1，只有 `bg` 列）的 `fts` 是虚拟表，SQLite 不支持
        ALTER 加列。若不拦，查询会因 `uni:` 列不存在而报错——虽然外层
        会降级到 git grep，但那是「静默变慢」，用户不会意识到索引已失效。
        这里直接抛错，让构建/启动路径给出明确指引。
        """
        row = self.con.execute("SELECT value FROM state WHERE key='schema'").fetchone()
        if row is None:
            # 全新库，或旧库没有版本标记：看 fts 实际有没有 uni 列
            cols = {r[1] for r in self.con.execute("PRAGMA table_info(fts)")}
            if "uni" in cols:
                if not read_only:
                    self.set_state("schema", SCHEMA_VERSION)
                return
            if self.file_count() > 0:
                raise RuntimeError(
                    f"索引是旧版本（缺少 uni 列），无法原地升级：{self.db_path}\n"
                    "  请重新构建：python -m china_law_mcp.index.build --rebuild"
                )
            if read_only:
                raise RuntimeError(
                    f"索引未初始化，只读模式下无法建表：{self.db_path}\n  请先在宿主机构建索引"
                )
            # 空库但表已按新 schema 建好（上面的 executescript 不会重建已存在的表）
            self.con.execute("DROP TABLE IF EXISTS fts")
            self.con.execute(
                "CREATE VIRTUAL TABLE fts USING fts5(bg, uni, content='', "
                "contentless_delete=1, tokenize='unicode61')"
            )
            self.con.commit()
            self.set_state("schema", SCHEMA_VERSION)
            return
        if row[0] != SCHEMA_VERSION:
            raise RuntimeError(
                f"索引 schema 版本是 {row[0]}，当前需要 {SCHEMA_VERSION}：{self.db_path}\n"
                "  请重新构建：python -m china_law_mcp.index.build --rebuild"
            )

    def close(self) -> None:
        self.con.close()

    # ── 写入 ────────────────────────────────────────────

    def upsert(self, rel: str, text: str) -> None:
        """插入或更新一个文件。已存在则先删 FTS 条目再重插。"""
        row = self.con.execute("SELECT id FROM meta WHERE path=?", (rel,)).fetchone()
        if row:
            rid = row[0]
            self.con.execute("DELETE FROM fts WHERE rowid=?", (rid,))
        else:
            cur = self.con.execute("INSERT INTO meta(path) VALUES (?)", (rel,))
            rid = cur.lastrowid
        self.con.execute(
            "INSERT INTO fts(rowid, bg, uni) VALUES (?,?,?)",
            (rid, bigrams(text), unigrams(text)),
        )

    def remove(self, rel: str) -> None:
        row = self.con.execute("SELECT id FROM meta WHERE path=?", (rel,)).fetchone()
        if row:
            self.con.execute("DELETE FROM fts WHERE rowid=?", (row[0],))
            self.con.execute("DELETE FROM meta WHERE id=?", (row[0],))

    def commit(self) -> None:
        self.con.commit()

    def optimize(self) -> None:
        """合并 FTS5 段，缩小体积并加速查询。全量构建后调用一次。"""
        self.con.execute("INSERT INTO fts(fts) VALUES('optimize')")
        self.con.commit()

    def clear(self) -> None:
        """清空全部数据（全量重建用）。保留 schema 版本标记。"""
        self.con.executescript("DELETE FROM fts; DELETE FROM meta; DELETE FROM state;")
        self.con.commit()
        self.set_state("schema", SCHEMA_VERSION)

    # ── 查询（vendor 契约）──────────────────────────────

    def count(self, query: str, prefix: str | None = None) -> int | None:
        """命中文件数；查询无法表达时返回 None（vendor 走 git grep）。

        `prefix` 限定子目录（如 `地方/`），用于「按 tab 分目录检索」时仍走索引。

        ## 两条路径

        * 无分隔符（`违约金`）：bigram phrase 一次查完，毫秒级
        * 含分隔符（`合同 成立`）：AND 预筛 + 逐文件精确验证，见 `_match_phrase`
        """
        expr = query_expr(query)
        if expr is not None:
            if prefix:
                return self.con.execute(
                    "SELECT COUNT(*) FROM fts f JOIN meta m ON m.id=f.rowid "
                    "WHERE fts MATCH ? AND m.path LIKE ?",
                    (expr, prefix + "%"),
                ).fetchone()[0]
            return self.con.execute(
                "SELECT COUNT(*) FROM fts WHERE fts MATCH ?", (expr,)
            ).fetchone()[0]
        matched = self._match_phrase(query, prefix)
        return None if matched is None else len(matched)

    def candidate_paths(self, query: str, size: int, prefix: str | None = None) -> list[str] | None:
        """Whole-text candidates for one word of a ``find_provision`` query.

        Unlike :meth:`paths`, this deliberately does not apply the vendor's
        whole-query phrase semantics: ``find_provision`` scores several words
        against names and headings, so each word is an independent candidate
        set.  ``None`` means the query cannot be expressed safely and the
        caller must use its original git grep path.
        """
        expr = query_expr(query)
        if expr is None:
            return None
        cond = "fts MATCH ?"
        args: list = [expr]
        if prefix:
            cond += " AND m.path LIKE ?"
            args.append(prefix + "%")
        args.append(max(1, int(size)))
        sql = (
            "SELECT m.path FROM fts f JOIN meta m ON m.id=f.rowid "
            f"WHERE {cond} ORDER BY m.path LIMIT ?"
        )
        return [r[0] for r in self.con.execute(sql, args)]

    def paths(
        self, query: str, after: str | None, size: int, prefix: str | None = None
    ) -> list[str] | None:
        """按 path 的 UTF-8 字节升序分页，返回 after 之后最多 size 个。

        `after=None` 表示从第一个开始。返回空列表表示没有更多。
        `prefix` 限定子目录（如 `地方/`）。
        """
        expr = query_expr(query)
        if expr is not None:
            cond = "fts MATCH ?"
            args: list = [expr]
            if prefix:
                cond += " AND m.path LIKE ?"
                args.append(prefix + "%")
            if after is not None:
                cond += " AND m.path > ?"
                args.append(after)
            args.append(size)
            sql = (
                "SELECT m.path FROM fts f JOIN meta m ON m.id=f.rowid "
                f"WHERE {cond} ORDER BY m.path LIMIT ?"
            )
            return [r[0] for r in self.con.execute(sql, args)]

        matched = self._match_phrase(query, prefix)
        if matched is None:
            return None
        # matched 已按 UTF-8 字节升序（与 SQLite BINARY collation 一致）
        if after is not None:
            matched = [p for p in matched if p.encode() > after.encode()]
        return matched[:size]

    # ── 含分隔符查询：AND 预筛 + 精确验证 ───────────────

    def _match_phrase(self, query: str, prefix: str | None) -> list[str] | None:
        """返回真正含 `query` 这个连续串的文件（升序）；无法处理时 None。

        ## 为什么需要两条阶段

        bigram 索引把标点空白当分隔符丢弃，`合同成立` 与 `合同 成立` 的
        bigram 序列完全相同，**索引本身无法区分**。但契约
        （mcp_server.py:159）要求 phrase 语义：整个 query 是一个连续串。

        关键性质：**精确集 ⊆ AND 集**

            含连续串「合同 成立」的文件，必然同时含「合同」和「成立」

        所以用 AND 拿候选（毫秒级），再逐个读原文验证连续串（精确）。
        最终结果与 `git grep` 一致，不是近似。

        实测（全库 1,230,998 文件）：

            合同 成立      AND 候选 6,918 → 精确 0    2.71s（原 55s）
            违约金，利息    AND 候选   331 → 精确 0    0.06s
            劳动合同 试用期  AND 候选   279 → 精确 0    0.09s

        ## 什么时候返回 None

        * 查询不含分隔符（`query_expr` 已能精确表达，不该走到这）—— 理论
          上不会发生，保险起见返回 None
        * 含 vendor 的 `VARIANTS` 特殊字符（引号/破折号变体）—— 我们的
          正则不复刻那套展开，交回 vendor 更安全
        * 验证超时 —— 返回已确认部分会让 count/paths 不一致，故整体放弃
        """
        pattern = _phrase_pattern(query)
        if pattern is None:
            return None
        expr = _and_expr(query)
        if expr is None:
            return None

        # vendor 对一次查询会先后调 counts / paths / lines（mcp_server.py
        # 的 indexed()）。三者的候选集完全相同，若不缓存就要跑三遍全量验证
        # （实测 2.7s × 3）。缓存键是 (query, prefix)，只保留最近几次，
        # 因为并发请求极少、结果集也不大。
        key = (query, prefix)
        cached = self._phrase_cache.get(key)
        if cached is not None:
            self._phrase_cache.move_to_end(key)
            return cached

        cond = "fts MATCH ?"
        args: list = [expr]
        if prefix:
            cond += " AND m.path LIKE ?"
            args.append(prefix + "%")
        sql = f"SELECT m.path FROM fts f JOIN meta m ON m.id=f.rowid WHERE {cond} ORDER BY m.path"
        deadline = time.monotonic() + PHRASE_VERIFY_SECONDS
        out: list[str] = []
        for (rel,) in self.con.execute(sql, args):
            if time.monotonic() > deadline:
                logger.warning(
                    "phrase 验证超时（>%ss），放弃本次查询 q=%r",
                    PHRASE_VERIFY_SECONDS,
                    query,
                )
                return None
            text = self._read(rel)
            if text and _any_line_matches(pattern, text):
                out.append(rel)

        self._phrase_cache[key] = out
        self._phrase_cache.move_to_end(key)
        while len(self._phrase_cache) > _PHRASE_CACHE_SIZE:
            self._phrase_cache.popitem(last=False)
        return out

    # ── 状态 ────────────────────────────────────────────

    def get_state(self, key: str) -> str | None:
        row = self.con.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_state(self, key: str, value: str) -> None:
        self.con.execute(
            "INSERT INTO state(key,value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        self.con.commit()

    def file_count(self) -> int:
        return self.con.execute("SELECT COUNT(*) FROM meta").fetchone()[0]

    def dir_counts(self) -> dict[str, int]:
        """各顶层目录的条文文件数，如 `{"法律": 25609, "地方": 1041340, ...}`。

        只用于「收录范围」的规模说明，不参与检索。`GROUP BY` 在 123 万行上
        实测 2.3s，所以构建结束时算一次写进 `state`（见 `build.py`），
        查询时走 `cached_dir_counts()` 直接读。
        """
        rows = self.con.execute(
            "SELECT substr(path, 1, instr(path, '/') - 1) AS d, COUNT(*) FROM meta GROUP BY d"
        ).fetchall()
        return {d: n for d, n in rows if d}

    def cached_dir_counts(self) -> dict[str, int]:
        """读构建时缓存的目录计数；缓存缺失（旧索引）时现算一次并补写。"""
        raw = self.get_state("dir_counts")
        if raw:
            try:
                got = json.loads(raw)
                if isinstance(got, dict):
                    return {str(k): int(v) for k, v in got.items()}
            except (ValueError, TypeError):
                pass
        counts = self.dir_counts()
        self.set_state("dir_counts", json.dumps(counts, ensure_ascii=False))
        return counts

    def _read(self, rel: str) -> str | None:
        """读一个条文文件；读不到返回 None。

        语料里有 14 个路径在 git 索引中带 BOM（`\\ufeff`），磁盘上却不带
        （如 `规范性文件/国家税务总局/2003/\\ufeff国税发〔2003〕67号-...md`）。
        这是语料仓库自身的历史遗留：`git ls-tree` 给出带 BOM 的名字，工作区
        里的实际文件不带。直接读会 ENOENT。

        后果不只是「读不到」：`paths()` 会把这个文件当作合法命中返回，而
        `lines()` 读失败返回空列表，用户看到一条命中却点不开内容。故先去
        BOM 再试一次，与 `build.py:_read()` 保持同一口径。
        """
        for candidate in (rel, rel.replace("\ufeff", "")):
            try:
                return (self._repo / candidate).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
        return None

    def lines(
        self, query: str, names: list[str], most: int | None = None
    ) -> dict[str, list[tuple[int, str]]] | None:
        """给定文件列表，返回每个文件的命中行 [(行号, 原文), ...]。

        vendor 的 `lines` 钩子契约（mcp_server.py:173-177）：返回
        `{name: [(line number, line), ...]}`，行号升序。文件可以没有命中
        （返回空列表）。返回 None 表示索引不答，vendor 会 grep 这些文件。

        ## 为什么需要它

        没有 `lines` 时，vendor 拿到候选文件后仍要 `git grep` 这些文件取行
        （实测单页 0.17s）。有了它，直接读文件返回行，省掉 git 进程开销。

        ## 为什么读文件而不是存正文

        索引只存 bigram / unigram 倒排（3.6 KB/文件），不存正文——存正文会让
        索引膨胀到 9 GB。候选文件通常只有几十到几百个，读这些文件是毫秒级
        （实测 100 个文件 103ms）。

        ## 行级也必须按「整串连续」匹配

        vendor 的 `lines` 钩子（mcp_server.py:173-177）契约与 `counts` 一致：
        返回的是**含该 query 的行**。query 是 phrase 语义，所以行匹配必须是
        「这一行里连续出现整个 query」，不是「这一行含其中某个词」。

        早期版本把 query 按标点拆成段、行级用 OR，于是 `合同 成立` 会在
        「第二条 合同成立后生效」里返回命中——而契约要的连续串 `合同 成立`
        （中间带空格）在原文根本不存在。与 `query_expr()` 同源错误。

        两种查询统一用正则：无分隔符时正则是字面子串，含分隔符时按
        `_phrase_pattern` 的规则（空白折叠为 `\\s+`）。见 `_match_phrase`。
        """
        if query_expr(query) is not None:
            # 无分隔符：query 已是单个连续串，字面子串即 phrase 语义
            needle = query.strip()
            if not needle:
                return None
            pattern = re.compile(re.escape(needle))
        else:
            pattern = _phrase_pattern(query)
            if pattern is None:
                return None  # 交回 vendor（含 VARIANTS 字符 / 全空白）

        out: dict[str, list[tuple[int, str]]] = {}
        for rel in names:
            text = self._read(rel)
            if text is None:
                out[rel] = []
                continue
            rows: list[tuple[int, str]] = []
            for lineno, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    rows.append((lineno, line))
                    if most and len(rows) >= most:
                        break
            out[rel] = rows
        return out
