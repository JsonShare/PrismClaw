"""中文索引切分：bigram 主索引 + unigram 单字索引。

三条硬规则，都是实测踩出来的：

1. **标点必须分段**。早期版本先抹掉标点再切 bigram，把「合同，成立」拼成
   跨标点的 `同成`，导致「合同」误召回 8 个文件。按标点切段、段内独立切分后
   误召归零（20,000 个真实文件上 9 组查询误 0 漏 0）。

2. **查询与入库必须用同一套切分**。入库切 bigram，查询也切 bigram，再用
   FTS5 的 phrase 语法（`"违约 约金"`）要求 token 位置连续，等价于原文连续
   出现「违约金」。用 AND 连接会退化成超集（误召回）。

3. **单字必须单独一列**。bigram 表达不了「法」这种单字查询，早期只能返回
   None 让 vendor 退回全量 git grep——实测 31 秒且因 vendor 的
   `SCAN_SECONDS=30` 直接返回 0 条（看起来像「查无此词」，实际是超时）。
   `uni` 列存「该文件出现过哪些字」（每文件去重），单字查询走它。

为什么不用 FTS5 内置的 trigram 分词器：它对 2 字查询直接返回 0 条
（实测 `'合同' -> 0 个文件`），而中文两字词是最高频的查询形式。

## uni 列的代价与取舍

实测 20,000 个真实条文：

    bg      71.05 MB（3.6 KB/文件）
    bg+uni  91.25 MB（4.7 KB/文件）   +28%

28% 是可接受的代价：单字查询从「31 秒且常超时返回 0」变成 0.6ms 计数 /
6.9ms 分页。`uni` 存的是**去重后的字集合**（不是全文 unigram 串），所以
高频字（「的」出现在 93% 的文件里）不会让索引爆炸。
"""

from __future__ import annotations

import re

# 只保留中日韩汉字、字母、数字、下划线；其余（标点、空白、符号）一律视为分隔。
# 与 FTS5 unicode61 的「字母/数字」判定基本一致，保证两侧切分口径相同。
_SEG = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)


def _grams(seg: str) -> list[str]:
    """一个无分隔段的 bigram 列表（len < 2 返回空）。"""
    return [seg[i : i + 2] for i in range(len(seg) - 1)]


def bigrams(text: str) -> str:
    """正文 → 空格连接的 bigram 串，供 FTS5 的 `bg` 列入库。"""
    out: list[str] = []
    for seg in _SEG.split(text):
        if len(seg) >= 2:
            out.extend(_grams(seg))
    return " ".join(out)


def unigrams(text: str) -> str:
    """正文 → 空格连接的**去重**单字串，供 FTS5 的 `uni` 列入库。

    去重是关键：`uni` 只需回答「这个字在不在这个文件里」，重复出现没有
    额外信息，却会让高频字（的/是/法）的倒排膨胀数倍。

    只保留汉字/字母/数字，与 bigrams 同一套 `_SEG` 口径——两侧口径不同
    会导致单字查询与多字查询的召回集合对不上。
    """
    seen: set[str] = set()
    for seg in _SEG.split(text):
        seen.update(seg)
    return " ".join(sorted(seen))


def query_expr(query: str) -> str | None:
    """查询 → FTS5 MATCH 表达式；无法精确表达时返回 None（vendor 走 git grep）。

    ## 契约要求：整个 query 是一个 phrase

    vendor 的钩子契约（mcp_server.py:159）写得很明确：

    > the number of its files that contain the query: **its words as a
    > phrase**, whole words, whatever the case or the diacritics

    即索引的职责是「把 query 当成**一个连续串**去数文件」，不是「把词拆开
    分别匹配」。所以：

    * `违约金`      → `bg:"违 约 约金"`，要求原文连续出现
    * `法`          → `uni:"法"`，单字
    * `合同 成立`   → **None**（见下）
    * `违约金，利息` → **None**（见下）

    ## 为什么含分隔符的查询必须返回 None

    bigram 索引在入库时把标点和空白当分隔符丢掉（`_SEG`），所以：

        原文「合同成立」 → bigram 序列 = 合同 同成 成立
        原文「合同 成立」→ bigram 序列 = 合同 同成 成立   ← 完全相同

    也就是说，bigram 层面**无法区分「合同成立」与「合同 成立」**。若按
    段落拆成 AND（`bg:"合 同" AND bg:"成 立"`），会得到「两个词都出现过」
    的超集——而契约要的是「连续串出现过」。

    实测这个错误的严重性（`git grep -F '合同 成立'` 全库 0 个文件）：

        走索引      100 条 / total 125
        契约要求     0 条

    多出来的 125 条全是误报。更糟的是 vendor 的多词降级只在
    `n_files == 0` 时启动（mcp_server.py:7040），索引谎报 125 让降级
    **永远进不去**，用户拿到的是一批不相关文件。

    ## 所以：拿不准就交回 vendor

    返回 None 时 vendor 对该 corpus 走 `git grep`，语义一定正确（`loose_pattern`
    会把空格折叠并匹配一个或多个空格，标点按字面匹配）。代价是慢（约 14s），
    但这类查询本来就少（用户很少在词之间打空格或标点），正确性优先。

    这是契约明确允许的降级路径：「A corpus left out of the answer is grepped
    as ever; None, or an exception, and all of them are.」
    """
    # 与 vendor 的 text_arg 一致：先看首尾；它只 strip，不动内部
    text = query.strip()
    if not text:
        return None

    # 含内部分隔符（空格/标点/符号）→ 交给 git grep。
    # 只要出现一次「非 \w 且非汉字」，就说明它不是一个连续串。
    if _SEG.search(text):
        return None

    if len(text) == 1:
        return f'uni:"{text}"'
    return 'bg:"' + " ".join(_grams(text)) + '"'
