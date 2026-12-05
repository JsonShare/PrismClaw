"""全文索引构建 CLI。

    python -m china_law_mcp.index.build --rebuild      # 全量重建
    python -m china_law_mcp.index.build                # 增量（按 git diff）
    python -m china_law_mcp.index.build --ensure       # 启动对齐（缺失只报告，过期就增量）
    python -m china_law_mcp.index.build --stats        # 只看索引状态

索引位置（硬约束）：与语料同级，即 `<语料根>/../law-fts/law-fts.db`。
默认语料根 `~/.prismclaw/database/china-law`，故索引在
`~/.prismclaw/database/law-fts/`。`CLM_ACTS_ROOT` 改了，索引位置自动跟随。

## 为什么读工作区而不是 git cat-file

实测：工作区直接读 5,700 文件/秒；`git cat-file --batch` 读 2,000 个文件要
8.85s（约 226 文件/秒），慢 25 倍。语料工作区与 HEAD 一致（抽样 SHA1 比对
5/5 相同），所以直接读工作区。

## 为什么不用 git status

`git status` 要 stat 全部 104 万个文件，会跑很久，且需要写 `.git/index.lock`
（沙箱下会被拦）。这里只用 `git ls-tree` 与 `git diff --name-status`，
两者都只读 object 库、不写锁。

## 过滤规则必须与 vendor 一致

vendor 的 `indexed_file()`（mcp_server.py:260）只统计「条文」：`.md`、
路径深度 >= 3、非语料自身文档。索引若多算或少算，counts 与 paths 会和
git grep 对不上，导致结果条数虚高或漏召回。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from .store import Store

logger = logging.getLogger("china_law_mcp.index.build")

# 与 vendor mcp_server.py:54 的 NOT_LAW 逐字一致。
# 语料自身的文档（README/LICENSE/CHANGELOG…）不是法律条文，不参与检索。
#
# 注意：vendor 把它作用在**带 corpus 前缀的完整路径**上
# （`china/national/acts/README.md`），不是相对路径。这会让第 3 条分支
# `^(AGENTS|...|CITATION)\.md$` 永远不生效（`^` 碰到 corpus 前缀就不匹配），
# 因此语料根目录的 `COVERAGE.md` / `PLAN.md` / `AGENTS.md` 都会被 vendor
# 当作条文收录。这是 vendor 的行为，索引必须照做——否则 counts 与
# git grep 的结果会对不上。见 `indexed_file()`。
NOT_LAW = re.compile(
    r"(^|/)(README|LICENSE|REPRODUCE|KORREKTUREN|CHANGELOG|RESEARCH)[^/]*$"
    r"|(^|/)(tools|tests|data|build|\.github)/"
    r"|^(AGENTS|CLAUDE|ACTS|SOURCES|CONTRIBUTING|SECURITY|NOTICE|CITATION)\.md$"
)

# vendor 的 corpus 前缀。`indexed_file()` 拼出完整路径后再跑 NOT_LAW，
# 与 vendor 严格同构。
CORPUS = "china/national/acts"

# 每多少文件提交一次事务。太小则慢，太大则崩溃时丢进度。
COMMIT_EVERY = 5000

# `optimize()` 只在改动量大时才跑：它要重写整棵 FTS 段树。
# 实测在 1,230,851 文件 / 305,738 个段上，单文件增量也会被 optimize 拖到 14.9s
# （索引写入本身只有 16ms）；而少量新段不影响查询正确性，只是查询略慢。
# 阈值取「变更文件占全量 1%」与 200 个两者较小值，保证日常 pull 秒级完成。
OPTIMIZE_RATIO = 0.01
OPTIMIZE_MIN = 200


def indexed_file(rel: str) -> bool:
    """与 vendor 的 `indexed_file` 逐条等价：条文，不是语料自己的文档。

    vendor（mcp_server.py:260）原文：

        path = f'{corpus}/{rel}'          # china/national/acts/宪法/第067条.md
        return not (NOT_LAW.search(path) or not path.endswith('.md')
                    or path.count('/') < 3 or rel.startswith(':'))

    ## 两个「看起来该排除、vendor 却收录」的陷阱

    **陷阱 1：深度条件恒不成立。** `china/national/acts` 前缀自带 3 个斜杠，
    任何 `path` 都 >= 3，`path.count('/') < 3` 永远 False。所以 vendor 只按
    `.md` / `NOT_LAW` / `:` 前缀三条过滤。

    **陷阱 2：NOT_LAW 的第 3 条分支永远不生效。** 它写成
    `^(AGENTS|CLAUDE|...|CITATION)\\.md$`，`^` 锚定的是带 corpus 前缀的完整
    路径，`china/national/acts/AGENTS.md` 不匹配。结果是语料根目录的
    `COVERAGE.md` / `PLAN.md` / `AGENTS.md` 都被 vendor 当作条文。

    ## 踩过的坑（都通过过「完整性校验」）

        只按 rel 跑 NOT_LAW 且要求 rel.count('/') >= 2
            → 漏收 宪法/第067条.md 等 145 个一级目录文件
        改成 rel.count('/') >= 1
            → 漏收 COVERAGE.md / PLAN.md 两个根目录文件
        NOT_LAW 作用于 rel 而非完整 path
            → 多排除 AGENTS.md 这类文件（vendor 会收录）

    前两次能通过校验，是因为校验脚本复用了同一个错误规则——自己验证自己。
    `tests/test_index.py` 现在直接 import vendor 的 `indexed_file` 做交叉
    验证，不再允许自证。
    """
    path = f"{CORPUS}/{rel}"
    return not (
        NOT_LAW.search(path)
        or not path.endswith(".md")
        or path.count("/") < 3
        or rel.startswith(":")
    )


def _git(repo: Path, *args: str) -> str:
    """跑一条只读 git 命令。`core.quotepath=off` 保证中文路径不被转义。"""
    return subprocess.run(
        ["git", "-c", "core.quotepath=off", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def git_files(repo: Path) -> list[str]:
    """HEAD 里全部条文文件（corpus 内相对路径）。"""
    out = _git(repo, "ls-tree", "-r", "--name-only", "HEAD")
    return [p for p in out.splitlines() if indexed_file(p)]


def _has_commit(repo: Path, rev: str) -> bool:
    """`rev` 是否还在仓库里（`git pull` 后历史被改写时会不在）。"""
    return (
        subprocess.run(
            ["git", "cat-file", "-e", f"{rev}^{{commit}}"], cwd=repo, capture_output=True
        ).returncode
        == 0
    )


def changed_files(repo: Path, since: str) -> tuple[list[str], list[str]]:
    """相对 `since` 的变更：(新增或修改, 删除)。"""
    out = _git(repo, "diff", "--name-status", since, "HEAD")
    added: list[str] = []
    removed: list[str] = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status, path = parts[0], parts[-1]
        if not indexed_file(path):
            continue
        if status.startswith("D"):
            removed.append(path)
        else:
            added.append(path)
    return added, removed


def head_sha(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD").strip()


def _read(repo: Path, rel: str) -> str | None:
    """读一个条文文件；读不到返回 None。

    语料里有 14 个路径在 git 索引中带 BOM（`\\ufeff`），磁盘上却不带
    （如 `规范性文件/国家税务总局/2003/\\ufeff国税发〔2003〕67号-...md`）。
    这是语料仓库自身的历史遗留，不是我们的 bug。直接读会 ENOENT，故去掉
    BOM 再试一次；仍失败才跳过。
    """
    for candidate in (rel, rel.replace("\ufeff", "")):
        try:
            return (repo / candidate).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
    logger.warning("读取失败，跳过 %r", rel)
    return None


def build(repo: Path, db: Path, *, rebuild: bool) -> int:
    """构建或增量更新索引。返回处理的文件数。"""
    if not (repo / ".git").exists():
        logger.error("语料不是 git 仓库：%s", repo)
        return 0

    store = Store(db)
    try:
        head = head_sha(repo)

        if rebuild:
            logger.info("全量重建：清空现有索引")
            store.clear()
            todo, gone = git_files(repo), []
        else:
            since = store.get_state("head")
            if since == head:
                logger.info("索引已是最新（%s），%d 个文件", head[:12], store.file_count())
                return 0
            if since is None:
                logger.info("首次构建：索引 HEAD 全部文件")
                todo, gone = git_files(repo), []
            elif not _has_commit(repo, since):
                # 语料历史被改写（force push / 重新克隆），旧 HEAD 已不存在，
                # 无法 diff。只能全量对齐——否则索引会永远停留在旧状态。
                logger.warning("索引记录的 HEAD %s 已不在仓库中，全量重建", since[:12])
                store.clear()
                todo, gone = git_files(repo), []
            else:
                logger.info("增量更新：%s → %s", since[:12], head[:12])
                todo, gone = changed_files(repo, since)

        logger.info("待索引 %d 个文件，待删除 %d 个", len(todo), len(gone))
        t0 = time.perf_counter()
        done = 0
        for rel in todo:
            text = _read(repo, rel)
            if text is None:
                continue
            store.upsert(rel, text)
            done += 1
            if done % COMMIT_EVERY == 0:
                store.commit()
                rate = done / (time.perf_counter() - t0)
                logger.info("  %d/%d  %.0f 文件/秒", done, len(todo), rate)

        for rel in gone:
            store.remove(rel)

        store.commit()
        # optimize 只在改动量大时做，见 OPTIMIZE_RATIO 的注释。
        changed = done + len(gone)
        total = store.file_count() or 1
        if rebuild or changed >= max(OPTIMIZE_MIN, total * OPTIMIZE_RATIO):
            logger.info("合并索引段（optimize，改动 %d 个文件）…", changed)
            store.optimize()
        else:
            logger.info("改动 %d 个文件，跳过 optimize（轻量增量）", changed)
        store.set_state("head", head)
        # 目录计数缓存：`GROUP BY` 在 123 万行上要 2.3s，不能每次查「收录范围」
        # 都现算。构建结束时算一次，检索侧直接读 state。
        store.set_state(
            "dir_counts", json.dumps(store.dir_counts(), ensure_ascii=False)
        )

        elapsed = time.perf_counter() - t0
        size_mb = db.stat().st_size / 1024 / 1024 if db.exists() else 0
        logger.info(
            "完成：%d 个文件，%.1fs，索引 %.0f MB，总计 %d 个文件",
            done, elapsed, size_mb, store.file_count(),
        )
        return done
    finally:
        store.close()


def ensure(repo: Path, db: Path) -> int:
    """启动对齐：索引过期就增量更新，索引不存在就只报告（不阻塞启动）。

    与 `build()` 的区别只在于「索引不存在」时的行为：`build()` 会从头构建
    123 万个文件（约 8 分钟），`ensure()` 认为首次构建应由人显式执行
    （`--rebuild`），启动路径不能悄悄跑几分钟。索引缺失时 vendor 自动退回
    git grep，慢但正确。

    并发保护：多个进程同时启动（start-local.sh 与 make mcp-law-http）时，
    只有拿到锁的那个做增量，其余立即返回。增量本身是幂等的，不需要排队。
    """
    import fcntl  # noqa: PLC0415 — 仅启动路径用，不拖慢常规 CLI

    if not db.is_file():
        logger.warning(
            "全文索引不存在：%s\n"
            "  检索将走 git grep（慢）。首次构建请执行：\n"
            "    python -m china_law_mcp.index.build --rebuild",
            db,
        )
        return 0

    db.parent.mkdir(parents=True, exist_ok=True)
    lock_path = db.parent / "law-fts.lock"
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            logger.info("另一个进程正在更新索引，跳过本次对齐")
            return 0
        return build(repo, db, rebuild=False)


def stats(db: Path) -> None:
    """打印索引状态，不构建。"""
    if not db.is_file():
        print(f"索引不存在：{db}")
        return
    store = Store(db)
    try:
        print(f"索引文件：{db}")
        print(f"  大小：{db.stat().st_size / 1024 / 1024:.0f} MB")
        print(f"  文件数：{store.file_count():,}")
        print(f"  已索引 HEAD：{store.get_state('head') or '(未记录)'}")
    finally:
        store.close()


def default_db(repo: Path) -> Path:
    """索引与语料同级：`<语料根>/../law-fts/law-fts.db`。"""
    return repo.parent / "law-fts" / "law-fts.db"


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(message)s")
    ap = argparse.ArgumentParser(
        prog="python -m china_law_mcp.index.build",
        description="构建法律语料的全文索引（SQLite FTS5 bigram）",
    )
    ap.add_argument(
        "--repo",
        default=os.environ.get("CLM_ACTS_ROOT", "~/.prismclaw/database/china-law"),
        help="语料仓库路径（默认取 CLM_ACTS_ROOT）",
    )
    ap.add_argument("--db", default=None, help="索引文件路径（默认 <repo>/../law-fts/law-fts.db）")
    ap.add_argument("--rebuild", action="store_true", help="全量重建，忽略已有索引")
    ap.add_argument(
        "--ensure",
        action="store_true",
        help="启动对齐：过期则增量，索引缺失只报告不构建",
    )
    ap.add_argument("--stats", action="store_true", help="只打印索引状态")
    args = ap.parse_args(argv)

    repo = Path(args.repo).expanduser().resolve()
    db = Path(args.db).expanduser().resolve() if args.db else default_db(repo)

    if args.stats:
        stats(db)
        return 0

    if args.ensure:
        ensure(repo, db)
        return 0

    build(repo, db, rebuild=args.rebuild)
    return 0


if __name__ == "__main__":
    sys.exit(main())
