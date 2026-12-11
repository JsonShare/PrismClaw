"""Hands stdio to the vendored upstream server, reading the clone named by ``CLM_GLOBAL_LAW_ROOT``.

Upstream: https://github.com/lexifina/global-law (CC0). ``vendor/global-law/tools/`` holds
``mcp_server.py``, ``law.py``, ``usc_cite.py`` and ``freshness.py`` verbatim, except ``law.ROOT``
in ``law.py`` reads ``GLOBAL_LAW_ROOT`` so the server can live in this package.

The upstream server speaks MCP over stdio itself: this module never writes to stdout.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

from .citations import CitationConfig

logger = logging.getLogger("china_law_mcp.official")

VENDOR_TOOLS = Path(__file__).resolve().parents[2] / "vendor" / "global-law" / "tools"

_CLONE_HINT = (
    "语料布局（两者都要保留 .git，历史与按日期读取都依赖它）：\n"
    "  ~/.prismclaw/database/global-law   # git clone --depth 1 https://github.com/lexifina/global-law\n"
    "  ~/.prismclaw/database/china-law    # git clone https://github.com/lexifina/china-law\n"
    "启动时会自动把 global-law/china/national/acts 链到 china-law（已有子模块则不动）。\n"
    "可用 CLM_GLOBAL_LAW_ROOT / CLM_ACTS_ROOT 改这两个位置。"
)


def ensure_acts(root: Path, acts_root: Path | None) -> str | None:
    """Point ``root/china/national/acts`` at a separately kept clone, when it is not there.

    Upstream reads a corpus's provisions with git run *inside* the corpus repo, so a symlink to
    another clone works and keeps ``git pull`` on that clone the one way to update the law. A
    submodule already checked out at that path is left alone; the empty folder a plain ``git
    clone`` leaves for an uninitialised submodule is replaced.

    Returns how to make the link by hand when the clone is not writable.
    """
    acts = root / "china" / "national" / "acts"
    manual = f"ln -s {acts_root} {acts}"
    if (acts / ".git").exists():
        return None
    if acts_root is None or not (acts_root / ".git").exists():
        return None
    try:
        if acts.is_symlink():
            acts.unlink()
        elif acts.is_dir():
            if any(acts.iterdir()):
                return None
            acts.rmdir()
        acts.parent.mkdir(parents=True, exist_ok=True)
        acts.symlink_to(acts_root, target_is_directory=True)
    except OSError as exc:
        logger.error("无法建立软链（%s），请手动执行：ln -s %s %s", exc, acts_root, acts)
        return manual
    logger.info("已把 %s 指向 %s", acts, acts_root)
    return None


def tree_ready(root: Path) -> bool:
    """Whether ``root`` is a global-law clone with China's acts checked out.

    ``acts/.git`` is what the upstream server itself tests before it will read a corpus,
    so an interrupted ``submodule update`` is reported here rather than deep inside it.
    """
    acts = root / "china" / "national" / "acts"
    return (root / "manifest.json").is_file() and (acts / ".git").exists()


def _fatal(message: str) -> None:
    """启动失败的诊断：同时进日志和 stderr。

    只写 logger 不够——stdio 分支的父进程收 stderr，但文件日志（logkit）
    可能尚未装上，也不保证被重定向；启动期致命错误必须在 stderr 可见。
    """
    logger.error(message)
    print(f"china-law-mcp: {message}", file=sys.stderr)


def launch(
    root: Path,
    jurisdictions: str = "china",
    acts_root: Path | None = None,
    citation_config: CitationConfig | None = None,
) -> None:
    if not (root / "manifest.json").is_file():
        _fatal(f"没有可用的 global-law 克隆：{root}\n{_CLONE_HINT}")
        raise SystemExit(2)

    ensure_acts(root, acts_root)

    if not tree_ready(root):
        _fatal(f"{root} 里没有可读的中国法语料（china/national/acts）\n{_CLONE_HINT}")
        raise SystemExit(2)
    os.environ["GLOBAL_LAW_ROOT"] = str(root)
    if jurisdictions:
        os.environ["GLOBAL_LAW_JURISDICTIONS"] = jurisdictions
    sys.path.insert(0, str(VENDOR_TOOLS))

    import mcp_server  # noqa: PLC0415 - imported once GLOBAL_LAW_ROOT is in the environment

    from .citation_router import install as install_citation_router  # noqa: PLC0415

    install_citation_router(mcp_server, citation_config)
    index = _mount_search_index(mcp_server, acts_root)
    _mount_find_fastpath(mcp_server, index, _CITATION_CORPUS)
    _mount_tree_cache(acts_root)
    mcp_server.main()


_CITATION_CORPUS = "china/national/acts"


def _scope_grep_cmd(cmd: list[str], scope: str, corpus: str) -> list[str]:
    """Replace ``*.md`` with the active scope's recursive pathspec.

    vendor's ``find_provision`` greps the whole corpus and only then applies
    ``in_scope`` in Python.  On china-law that is ~79s even when the caller
    names one act; the same grep with a folder pathspec is ~0.07s.

    Only the final generic ``*.md`` pathspec of a ``git grep`` is replaced.
    Unknown/non-corpus scopes and user inputs containing pathspec magic stay
    untouched, so this cannot widen or change an unrelated search.
    """
    if len(cmd) < 4 or cmd[0] != "git" or "grep" not in cmd[:4]:
        return cmd
    if not scope or not scope.startswith(corpus + "/"):
        return cmd
    rel = scope[len(corpus) + 1 :].strip("/")
    if not rel or any(ch in rel for ch in "*?[]\\:()") or "\x00" in rel:
        return cmd
    if cmd[-1] != "*.md":
        return cmd
    if rel.endswith(".md"):
        return [*cmd[:-1], rel]
    return [*cmd[:-1], f":(glob){rel}/**/*.md"]


def _mount_scope_grep(mcp_server: Any, corpus: str) -> None:
    original = mcp_server.git_run

    def git_run_with_scope(cmd: list[str], **kwargs):
        scope = getattr(mcp_server._call, "scope", "") or ""
        return original(_scope_grep_cmd(cmd, scope, corpus), **kwargs)

    mcp_server.git_run = git_run_with_scope


_ARTICLE_TOKEN_RE = re.compile(
    r"第[0-9〇零一二两三四五六七八九十百千万]+条(?:之[一二三四五六七八九十]+)?|\d{1,5}"
)


def _bare_article_keys(query: str) -> set[tuple[int, str]] | None:
    """Return article keys only when the whole query is bare article numbers.

    "第四十条" / "40" / "第四十条 第四十一条" qualify.  "劳动合同法 第四十条"
    does not: that belongs to the deterministic act+article resolver.
    """
    matches = list(_ARTICLE_TOKEN_RE.finditer(query))
    if not matches:
        return None
    residue = _ARTICLE_TOKEN_RE.sub("", query)
    if residue.strip(" \t,，、;；和及与"):
        return None
    from .citations import CitationError, article_heading  # noqa: PLC0415

    keys: set[tuple[int, str]] = set()
    for match in matches:
        token = match.group(0)
        if token.isdigit():
            keys.add((int(token), ""))
            continue
        try:
            parsed = article_heading(token)
        except CitationError:
            return None
        if parsed is None:
            return None
        keys.add(parsed)
    return keys or None


def _fts_find(mcp_server: Any, args: dict) -> tuple[str, dict] | None:
    """Fast ``find_provision`` for one continuous Chinese keyword.

    Returns ``None`` when the caller should use vendor's original handler.
    FTS supplies a full-text candidate superset; headings are read from the
    pinned HEAD blob and path matches are added separately, so this does not
    confuse "as in force today" with ``find_provision``'s path/heading search.
    """
    query = str(args.get("query") or "").strip()
    index = getattr(mcp_server, "search_index", None)
    if not query:
        return None
    bare_articles = _bare_article_keys(query)
    if bare_articles is None:
        if index is None or not any("\u3400" <= ch <= "\u9fff" for ch in query):
            return None
        # Chinese act + article forms belong to the deterministic citation router.
        if re.search(r"第[0-9〇零一二两三四五六七八九十百千万]+条", query):
            return None
        from .index.tokenizer import query_expr  # noqa: PLC0415

        if query_expr(query) is None:
            return None
    scope = mcp_server.scope_arg(args)
    if scope and scope != _CITATION_CORPUS and not scope.startswith(_CITATION_CORPUS + "/"):
        return None
    # Candidate probes are deliberately bounded; deep offsets need vendor's
    # full ranking/pagination rather than a partial first page.
    if int(args.get("offset") or 0) + int(args.get("max_results") or 15) > 100:
        return None
    if mcp_server.acts_named(query, scope):
        return None
    sha = mcp_server.corpus_head(_CITATION_CORPUS)
    if not sha:
        return None
    if bare_articles is None and (index is None or not index.head_matches(sha)):
        return None

    inner = ""
    prefix = None
    if scope.startswith(_CITATION_CORPUS + "/"):
        inner = scope[len(_CITATION_CORPUS) + 1 :].strip("/")
        prefix = inner + "/"
    names = (
        mcp_server.names_under(_CITATION_CORPUS, sha, inner)
        if inner
        else mcp_server.names_of(_CITATION_CORPUS, sha)
    )
    folded = query.casefold()
    if bare_articles is not None:
        # Bare article numbers are path patterns, not full-text words.  This
        # avoids 17k body candidates and reads only actual article files.
        from .citations import article_heading  # noqa: PLC0415

        candidates = {
            n
            for n in names
            if n.endswith(".md") and article_heading(n.rsplit("/", 1)[-1][:-3]) in bare_articles
        }
    else:
        assert index is not None
        total = index.candidate_count(query, prefix=prefix)
        if total is None or total > 20_000:
            return None
        candidates = set(index.candidate_paths(query, 20_000, prefix=prefix) or [])
        candidates.update(n for n in names if folded in n.casefold())
    paths = sorted(n for n in candidates if n.endswith(".md"))
    if not paths:
        return None

    headings = mcp_server.read_headings(_CITATION_CORPUS, sha, tuple(paths))
    path_rows = [n for n in paths if folded in n.casefold()]
    heading_rows = [
        n
        for n in paths
        if n not in set(path_rows)
        and (bare_articles is not None or folded in (headings.get(n) or "").casefold())
    ]
    rows: list[dict[str, Any]] = []
    for matched_in, ordered, score in (
        ("heading", heading_rows, 10),
        ("path", path_rows, 8),
    ):
        for name in ordered:
            rows.append(
                {
                    "path": f"{_CITATION_CORPUS}/{name}",
                    "heading": headings.get(name, ""),
                    "score": score,
                    "matched_in": matched_in,
                }
            )

    offset = max(0, int(args.get("offset") or 0))
    limit = max(1, min(int(args.get("max_results") or 15), 100))
    need = offset + limit
    # If headings/paths did not fill the page, use exact matching body lines.
    # Only a bounded prefix is read: a common word can otherwise make this
    # slower than the grep it replaces.
    text_exhausted = True
    if len(rows) < need:
        shown_names = {r["path"].split(_CITATION_CORPUS + "/", 1)[-1] for r in rows}
        remaining = [n for n in paths if n not in shown_names]
        probe = remaining[: max(0, 1000 - len(rows))]
        if len(remaining) > len(probe):
            text_exhausted = False
        line_map = (
            index.lines(query, _CITATION_CORPUS, sha, probe, most=1) if index is not None else {}
        ) or {}
        for name in probe:
            hits = line_map.get(name) or []
            if not hits:
                continue
            lineno, text = hits[0]
            rows.append(
                {
                    "path": f"{_CITATION_CORPUS}/{name}",
                    "heading": text.strip()[:160],
                    "line": lineno,
                    "score": 1,
                    "matched_in": "text",
                }
            )
            if len(rows) >= need:
                break

    if not rows:
        # Aliases, non-literal vendor forms and other special lookups may
        # still have an answer; preserve that behavior instead of a false 0.
        return None
    page_rows = rows[offset:need]
    total_known = len(rows) if text_exhausted else None
    page = mcp_server.page_of(total_known, len(page_rows), offset, at_least=len(rows))
    more = mcp_server.more_note(page, "matches")
    text = "\n".join(f"{r['path']}  {r['heading']}" for r in page_rows)
    if more:
        text += "\n" + more
    summary = (
        f"{len(rows) if total_known is not None else 'at least ' + str(len(rows))} "
        f"match(es) for {query!r} from the full-text index candidates."
    )
    return text, {
        "summary": summary,
        "results": page_rows,
        "page": page,
        "read_as": "index",
        "index_candidates": len(paths),
    }


def _keyword_find_wrapper(mcp_server: Any, original: Any):
    def run(args: dict):
        try:
            hit = _fts_find(mcp_server, args)
        except Exception:  # noqa: BLE001 - index must never break legal lookup
            logger.warning("find_provision FTS fast path failed; using vendor", exc_info=True)
            hit = None
        return hit if hit is not None else original(args)

    functools.update_wrapper(run, original)
    return run


def _mount_find_fastpath(mcp_server: Any, index: Any, corpus: str) -> None:
    """Apply safe ``find_provision`` accelerations without editing vendor."""
    _mount_scope_grep(mcp_server, corpus)
    if index is None:
        return
    original = mcp_server.HANDLERS.get("find_provision") or mcp_server.t_find_provision
    wrapped = _keyword_find_wrapper(mcp_server, original)
    mcp_server.t_find_provision = wrapped
    mcp_server.HANDLERS["find_provision"] = wrapped


def _mount_tree_cache(acts_root: Path | None) -> None:
    """让 vendor 的「按日期生效的树」跨进程复用，消除首次检索的 16–69 秒。

    ## 问题

    china-law 的 `law.in_order()` 返回 False（实测：74,294 个乱序事件、1,684 个
    追溯修正、15,069 个路径移动、26 个撤回）。此时 vendor 的 `t_search_law`
    会调 `law.corpus_tree(date, corpus)` 构建「按日期生效的树」：对 123 万个文件
    逐个选版本，再 `git update-index` + `git write-tree`。实测单次 **46–69 秒**。

    更糟的是这个树只活在**进程内** `_CACHE` 里：

    * `law._tree_store()` 用 `tempfile.mkdtemp()` 建临时对象目录，进程退出即删；
    * `law.corpus_tree()` 只查 `_CACHE`，**不查** `corpus_tree_id()` 已经落盘的
      `tree-ids-v1-*.json`。

    于是每次重启 MCP 服务，第一次检索都要重付这 16–69 秒。用户看到的
    「检索耗时 24.4 秒」正是它（业务层 10 个目录并发，但 vendor 单 worker 串行，
    第一个目录付建树成本，其余目录命中进程内缓存）。

    ## 修法（vendor 零改动，全部在挂载层 monkey-patch）

    1. **持久化 tree store**：把 `law._TREES['dir']` 指向
       `<acts_root>/../law-fts/trees`，让 `git write-tree` 产出的对象落盘。
       同时设 `GIT_ALTERNATE_OBJECT_DIRECTORIES`，让后续 git 命令能读到它们。
    2. **持久化 `_tree_days`**：它要加载 24MB 的 file-index（5.3s）+ 算 1,684 个
       overlay 的结束日（4.8s），合计 10.4s。按 `corpus@pin` 缓存到
       `trees/tree-days.json`。
    3. **`corpus_tree` 优先查盘上 tree-ids**：`corpus_tree_id(..., build=False)`
       命中 `tree-ids-v1-*.json` 就直接返回，不再建树。

    实测（query=违约金，scope=法律）：

        修复前：首次 55.31s，第二次 0.01s
        修复后：首次 10.98s（仅第一次建缓存），重启后首次 0.60s

    缓存 key 都带 `corpus@pin`，语料更新（pin 变）后自动失效重建，不会读到旧树。
    """
    if acts_root is None:
        return
    try:
        import json  # noqa: PLC0415

        import law  # noqa: PLC0415 - vendor 模块，已由 mcp_server 导入

        store = acts_root.parent / "law-fts" / "trees"
        store.mkdir(parents=True, exist_ok=True)
        (store / "objects").mkdir(parents=True, exist_ok=True)

        # 1. 持久化 tree store
        law._TREES["dir"] = store
        law._TREES["beat"] = time.time()
        os.environ["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(store / "objects")

        # 2. 持久化 _tree_days（按 corpus@pin）
        days_file = store / "tree-days.json"
        original_tree_days = law._tree_days

        def tree_days_cached(corpus: str, ix: dict):
            key = f"{corpus}@{law._at(ix)}"
            try:
                kept = (
                    json.loads(days_file.read_text(encoding="utf-8")) if days_file.is_file() else {}
                )
            except (OSError, ValueError):
                kept = {}
            if key in kept:
                return tuple(kept[key]) if kept[key] is not None else None
            got = original_tree_days(corpus, ix)
            kept[key] = list(got) if got is not None else None
            with contextlib.suppress(OSError):
                days_file.write_text(json.dumps(kept), encoding="utf-8")
            return got

        law._tree_days = tree_days_cached

        # 3. corpus_tree 优先查盘上 tree-ids
        original_corpus_tree = law.corpus_tree

        def corpus_tree_cached(date: str, corpus: str):
            try:
                return law.corpus_tree_id(date, corpus, build=False)
            except LookupError:
                return original_corpus_tree(date, corpus)
            except Exception:  # noqa: BLE001 - 缓存层任何异常都退回原实现
                return original_corpus_tree(date, corpus)

        law.corpus_tree = corpus_tree_cached

        logger.info("按日期树缓存已挂载：%s", store)
    except Exception:  # noqa: BLE001 - 缓存是加速手段，坏了不能让服务起不来
        logger.warning("按日期树缓存挂载失败，首次检索将重建树", exc_info=True)


def _mount_search_index(mcp_server, acts_root: Path | None) -> None:
    """挂载全文索引钩子（vendor 的 `search_index`，默认 None）。

    索引与语料同级：`<acts_root>/../law-fts/law-fts.db`。索引不存在时静默跳过，
    vendor 自动降级到 git grep——索引是加速手段，不是检索的前置条件。

    任何异常都只记日志：索引坏了绝不能让整个服务起不来。

    ## 为什么要包装 `scope_arg`

    vendor 只在 `scoped(corpus, scope) == ''`（scope 正好是 corpus 根）时才问
    索引。传 `china/national/acts/地方` 这种子目录，vendor 判定「scope 在
    corpus 内部」而跳过索引，退回全量 grep（实测「地方」单目录 16s）。

    而 manifest.json 里 china 只有 1 个 corpus（`china/national/acts`），
    `地方`/`法律`/`行政法规` 都是它内部的子文件夹。业务层按 tab 分目录检索时，
    10 个请求全部绕过索引。

    包装 `scope_arg` 把当前请求的 scope 记到 `_call` 上，`LawIndex` 据此加
    `path LIKE '地方/%'` 过滤。这样不改 vendor 的 `scoped` 判断（它还被
    `within()` 等 20 处调用，改了会破坏 grep 范围），只在索引层做适配。
    """
    if acts_root is None:
        return
    db = acts_root.parent / "law-fts" / "law-fts.db"
    if not db.is_file():
        logger.info("未找到全文索引（%s），检索将走 git grep", db)
        return
    try:
        from .index.hooks import LawIndex  # noqa: PLC0415

        index = LawIndex(db)
        mcp_server.search_index = index

        # 包装 scope_arg：把 scope 记到 _call，供 LawIndex 读取。
        # vendor 的 `_call` 是 threading.local，单 worker 线程下安全。
        original_scope_arg = mcp_server.scope_arg

        def scope_arg_with_index(args):
            scope = original_scope_arg(args)
            try:
                mcp_server._call.scope = scope
                index.set_scope(scope)
            except Exception:  # noqa: BLE001
                pass
            return scope

        mcp_server.scope_arg = scope_arg_with_index

        # 包装 index_counts / index_paths / index_lines：让子目录 scope 也能
        # 走索引。vendor 的 `able = [c for c in pins if scoped(c, scope) == '']`
        # 会把子目录排除，导致 `index_counts` 收到空列表、索引完全不被调用。
        #
        # 这里不改 `scoped` 本身（它还被 within() 等 20 处调用，改了会破坏
        # grep 范围），而是让索引函数在「scope 是本 corpus 的子目录」时自己
        # 补上 corpus——LawIndex 内部已按 scope 过滤，返回的正是该子目录的文件。
        original_index_counts = mcp_server.index_counts
        original_index_paths = mcp_server.index_paths
        original_index_lines = mcp_server.index_lines

        def _subdir_scope() -> str | None:
            """当前 scope 若是本 corpus 的子目录，返回它；否则 None。"""
            scope = getattr(mcp_server._call, "scope", "") or ""
            if scope.startswith("china/national/acts/"):
                return scope
            return None

        def index_counts_with_subdir(query, corpora, case_law):
            got = original_index_counts(query, corpora, case_law)
            if got:
                return got
            # vendor 因 scoped() 排除了 corpus（corpora 为空），这里补上
            if _subdir_scope() is None:
                return got
            return index.counts(query, ["china/national/acts"], case_law) or {}

        def index_paths_with_subdir(query, corpus, after, size):
            got = original_index_paths(query, corpus, after, size)
            if got is not None:
                return got
            if _subdir_scope() is None:
                return got
            return index.paths(query, corpus, after, size)

        def index_lines_with_subdir(query, corpus, rev, names, most=None):
            got = original_index_lines(query, corpus, rev, names, most)
            if got is not None:
                return got
            if _subdir_scope() is None:
                return got
            return index.lines(query, corpus, rev, names, most)

        mcp_server.index_counts = index_counts_with_subdir
        mcp_server.index_paths = index_paths_with_subdir
        mcp_server.index_lines = index_lines_with_subdir

        logger.info("全文索引已挂载：%s", db)
        return index
    except Exception:  # noqa: BLE001
        logger.warning("全文索引挂载失败，检索将走 git grep", exc_info=True)
        return None
