"""索引切分与查询表达式的正确性。

这些用例锁定三条实测出来的硬规则（见 index/tokenizer.py 的模块注释）：
标点分段、查询与入库同口径、单字走 uni 列。任何一条被改坏，
「合同」这类高频词会开始误召回或漏召回，而性能测试发现不了。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from china_law_mcp.index.store import Store, _and_expr, _phrase_pattern
from china_law_mcp.index.tokenizer import bigrams, query_expr, unigrams


def test_bigrams_do_not_cross_punctuation():
    """「合同，成立」不能在标点两侧拼出 `同成`——那会让「合同」误召回。"""
    grams = bigrams("合同，成立").split()
    assert "合同" in grams
    assert "成立" in grams
    assert "同成" not in grams


def test_bigrams_drop_separators():
    grams = bigrams("违约金：利息").split()
    assert grams == ["违约", "约金", "利息"]


def test_unigrams_are_deduplicated():
    """高频字只记一次：uni 列只回答「这个字在不在文件里」。"""
    assert unigrams("合同法合同法").split() == ["合", "同", "法"]


def test_query_expr_uses_uni_for_single_char():
    assert query_expr("法") == 'uni:"法"'


def test_query_expr_uses_phrase_for_multi_char():
    """多字必须是 phrase（位置连续），用 AND 会退化成超集。"""
    assert query_expr("违约金") == 'bg:"违约 约金"'


def test_query_expr_returns_none_for_separated_words():
    """含空格/标点的查询必须交回 vendor（返回 None）。

    vendor 契约（mcp_server.py:159）要求把 query 当**一个 phrase**。
    bigram 索引把标点空白当分隔符丢弃，`合同 成立` 与 `合同成立` 切出的
    bigram 序列完全相同，无法区分——所以只能用 git grep 保证语义。

    早期按段拆成 AND 是错的：`合同 成立` 全库 git grep 命中 0 个文件，
    索引却报了 125 条。
    """
    assert query_expr("合同 成立") is None
    assert query_expr("违约金，利息") is None
    assert query_expr("劳动合同 试用期") is None


def test_query_expr_keeps_continuous_phrase():
    """无分隔符的连续串照常走索引（phrase 语义）。"""
    assert query_expr("合同成立") == 'bg:"合同 同成 成立"'


def test_query_expr_returns_none_for_blank():
    assert query_expr("   ") is None
    assert query_expr("，。") is None
    assert query_expr("") is None


@pytest.fixture()
def store(tmp_path: Path) -> Store:
    repo = tmp_path / "china-law"
    (repo / "法律/民法典").mkdir(parents=True)
    (repo / "法律/民法典/a.md").write_text(
        "第一条 违约金按合同约定支付，依照本法执行。\n第二条 合同成立后生效。", encoding="utf-8"
    )
    (repo / "法律/民法典/b.md").write_text(
        "第三条 试用期不得超过六个月。\n第四条 本法自公布之日起施行。", encoding="utf-8"
    )
    s = Store(tmp_path / "law-fts" / "law-fts.db", repo=repo)
    for rel in ("法律/民法典/a.md", "法律/民法典/b.md"):
        s.upsert(rel, (repo / rel).read_text(encoding="utf-8"))
    s.commit()
    return s


@pytest.mark.parametrize(
    ("query", "expected"),
    [("法", 2), ("合同", 1), ("违约金", 1), ("试用期", 1), ("不存在的词", 0)],
)
def test_count(store: Store, query: str, expected: int):
    assert store.count(query) == expected


def test_single_char_query_is_served_by_index(store: Store):
    """单字曾经只能退回 git grep（31s 且超时返回 0），现在必须走索引。"""
    assert store.paths("法", None, 10) == ["法律/民法典/a.md", "法律/民法典/b.md"]


def test_lines_match_whole_phrase_only(store: Store):
    """行级也必须按整串连续匹配。

    a.md 第 2 行是「第二条 合同成立后生效。」——注意「合同成立」是连写的，
    中间没有空格。查询 `合同 成立`（带空格）是另一个串，不该命中它。
    """
    got = store.lines("合同 成立", ["法律/民法典/a.md"])
    assert got == {"法律/民法典/a.md": []}


def test_lines_finds_continuous_phrase(store: Store):
    got = store.lines("合同成立", ["法律/民法典/a.md"])
    assert got == {"法律/民法典/a.md": [(2, "第二条 合同成立后生效。")]}


def test_separated_query_uses_index_not_grep():
    """`_phrase_pattern` 必须是精确的整串匹配，且不含分隔符时返回 None。"""
    assert _phrase_pattern("合同 成立") is not None
    assert _phrase_pattern("合同 成立").search("第二条 合同成立后生效") is None
    assert _phrase_pattern("合同 成立").search("甲 合同\n成立 乙") is not None
    # 无分隔符 → 交给 query_expr 的 phrase 路径，不走验证
    assert _phrase_pattern("合同成立") is None


def test_phrase_pattern_bails_on_vendor_variants():
    """含 vendor 会展开的排版变体时返回 None，交回 vendor 避免漏匹配。"""
    assert _phrase_pattern('合同 "成立"') is None
    assert _phrase_pattern("合同 — 成立") is None


def test_and_expr_is_superset_of_phrase():
    """AND 表达式是精确结果的超集（这是整个方案的正确性前提）。"""
    assert _and_expr("合同 成立") == 'bg:"合同" AND bg:"成立"'
    assert _and_expr("法 合同") == 'uni:"法" AND bg:"合同"'
    assert _and_expr("   ") is None


def test_phrase_never_matches_across_lines():
    """vendor 的 git grep 逐行匹配，绝不跨行。

    语料里存在表格换行：

        对勘察、设计单位处合同
        （空行）
        约定的勘察费

    `合同\\s+约定` 若扫全文就会命中，git grep 不会。实测 `合同 约定`
    由此多报 2 个文件，且 lines() 对这些文件返回 0 行（自相矛盾）。
    """
    from china_law_mcp.index.store import _any_line_matches

    pat = _phrase_pattern("合同 约定")
    assert pat is not None
    cross = "对勘察、设计单位处合同\n\n约定的勘察费、设计费\n"
    assert _any_line_matches(pat, cross) is False
    same = "本合同 约定双方权利义务。\n"
    assert _any_line_matches(pat, same) is True


def test_count_and_paths_agree_on_separated_query(store: Store):
    """count 与 paths 对含分隔符查询必须一致（同一候选集、同一验证）。"""
    q = "合同 成立"
    n = store.count(q)
    p = store.paths(q, None, 10**6)
    assert n is not None and p is not None
    assert n == len(p)
    assert p == []  # fixture 里只有连写的「合同成立」


def test_paths_are_utf8_ordered(store: Store):
    """vendor 逐条校验 UTF-8 字节升序，BINARY collation 必须满足它。"""
    paths = store.paths("法", None, 10)
    assert paths == sorted(paths, key=lambda p: p.encode("utf-8"))


# ── 过滤口径 ──────────────────────────────────────────────
# 这一组锁定「索引收哪些文件」必须与 vendor 的 indexed_file 严格等价。
# 曾两次改错深度条件，导致 宪法 目录 145 个文件 + 2 个根目录文件被静默
# 排除，而完整性校验用同一错误规则自证通过。

@pytest.mark.parametrize(
    "rel",
    [
        "宪法/第067条.md",          # 一级目录 + 文件名（曾被 >=2 漏掉）
        "宪法/序言.md",
        "法律/民法典/第585条.md",   # 多级目录
        "COVERAGE.md",              # 根目录文件（曾被 >=1 漏掉）
        "PLAN.md",
        "案例/指导案例/第1号.md",
        "公报/2020/第01号/全文.md",
    ],
)
def test_indexed_file_includes_provisions(rel: str):
    from china_law_mcp.index.build import indexed_file

    assert indexed_file(rel) is True


@pytest.mark.parametrize(
    "rel",
    [
        "README.md",
        "法律/劳动合同法/README.md",
        "README.en.md",
        "REPRODUCE.md",
        "tools/x.md",
        "tests/x.md",
    ],
)
def test_indexed_file_excludes_corpus_documents(rel: str):
    from china_law_mcp.index.build import indexed_file

    assert indexed_file(rel) is False


def test_indexed_file_keeps_root_docs_the_vendor_keeps():
    """vendor 的 NOT_LAW 第 3 条分支带 `^` 锚定，碰到 corpus 前缀永不匹配，
    所以根目录的 COVERAGE.md / PLAN.md / AGENTS.md 会被当条文收录。

    这是 vendor 的行为，索引必须照做，否则 counts 与 git grep 对不上。
    """
    from china_law_mcp.index.build import indexed_file

    assert indexed_file("COVERAGE.md") is True
    assert indexed_file("PLAN.md") is True
    assert indexed_file("AGENTS.md") is True


def test_indexed_file_matches_vendor_exactly():
    """与 vendor 的 indexed_file 逐条对比，不是「看起来差不多」。"""
    import sys
    from pathlib import Path

    vendor = Path(__file__).resolve().parents[1] / "vendor" / "global-law" / "tools"
    sys.path.insert(0, str(vendor))
    try:
        import mcp_server
    finally:
        sys.path.remove(str(vendor))

    from china_law_mcp.index.build import indexed_file

    corpus = "china/national/acts"
    samples = [
        "宪法/第067条.md", "COVERAGE.md", "PLAN.md", "README.md",
        "法律/民法典/第585条.md", "法律/劳动合同法/README.md",
        "案例/指导案例/第1号.md", "tools/x.md", "AGENTS.md",
        "公报/2020/第01号/全文.md", ":memory:.md",
    ]
    for rel in samples:
        assert indexed_file(rel) == mcp_server.indexed_file(corpus, rel), rel
