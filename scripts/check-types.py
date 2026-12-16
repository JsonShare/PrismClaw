#!/usr/bin/env python3
"""mypy 类型闸门：只拦**新增**错误，存量由 baseline 冻结。

为什么需要它：`mypy --strict` 现在报 115 个存量错误，直接接进 CI 会长期全红，
团队只会把它关掉；而完全不接，像 `SummaryEngine(chunk_token_budget=...)` 那种
「重构时漏改一个入口」就会一直静默活下去（实测已发生两次）。

判据设计（不用行号做键）：
    baseline 键 = `相对路径|错误码`，值是条数。
    mypy 的行号随任何编辑漂移，把它当键会让 baseline 一改就失效、误报成灾。
    用「文件 + 错误码 + 条数」做键的代价是：修复一条、同文件新增一条同码错误
    不会报警——可接受，因为终点是清零，而不是永远靠 baseline 兜着。

用法：
    python scripts/check-types.py            # 比对，有新增则非零退出
    python scripts/check-types.py --update   # 清完一批后收缩 baseline
"""

from __future__ import annotations

import argparse
import collections
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND = REPO_ROOT / "backend"
BASELINE = BACKEND / "mypy-baseline.txt"

# mypy 的机器可读目标：`path:line: error: message  [code]`
_ERROR = re.compile(
    r"^(?P<path>[^:]+):(?P<line>\d+): error: (?P<msg>.*?)(?:\s+\[(?P<code>[\w-]+)\])?$"
)


def run_mypy() -> tuple[list[tuple[str, int, str, str]], str]:
    """跑 mypy，返回 (错误列表, 原始输出)。mypy 退出码不作为判定依据。"""
    proc = subprocess.run(
        [sys.executable, "-m", "mypy", "src/prismclaw"],
        cwd=BACKEND,
        capture_output=True,
        text=True,
    )
    out = proc.stdout + proc.stderr
    errors: list[tuple[str, int, str, str]] = []
    for line in out.splitlines():
        m = _ERROR.match(line.strip())
        if not m:
            continue
        rel = m.group("path").removeprefix("src/")
        errors.append(
            (rel, int(m.group("line")), m.group("msg"), m.group("code") or "?")
        )
    return errors, out


def key_of(rel: str, code: str) -> str:
    return f"{rel}|{code}"


def load_baseline() -> dict[str, int]:
    if not BASELINE.is_file():
        return {}
    counts: dict[str, int] = {}
    for raw in BASELINE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        key, _, num = line.rpartition(" ")
        if key:
            counts[key] = int(num)
    return counts


def write_baseline(counts: dict[str, int], total: int, files: int) -> None:
    lines = [
        "# mypy 存量错误基线 —— 只降不升。",
        "#",
        "# 键 = <src 下相对路径>|<错误码>  值 = 条数。刻意不含行号：行号随编辑漂移，",
        "# 用它做键会让 baseline 一改就失效。清完一个目录后运行：",
        "#     python scripts/check-types.py --update",
        "#",
        "# 只允许通过 --update 收缩；不要手工往这里添加条目来「让 CI 变绿」。",
        f"# 生成时：{total} errors / {files} files",
        "",
    ]
    for key in sorted(counts):
        lines.append(f"{key} {counts[key]}")
    BASELINE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--update", action="store_true", help="用当前结果重写 baseline")
    args = parser.parse_args()

    errors, raw = run_mypy()
    current = collections.Counter(key_of(rel, code) for rel, _, _, code in errors)
    files = len({rel for rel, _, _, _ in errors})

    if args.update:
        write_baseline(dict(current), len(errors), files)
        print(f"baseline 已更新：{len(errors)} errors / {files} files → {BASELINE}")
        return 0

    baseline = load_baseline()
    if not baseline and not BASELINE.is_file():
        print(f"[FAIL] 缺少基线文件 {BASELINE}；先跑 --update 冻结存量。")
        return 2

    new_groups: dict[str, list[str]] = collections.defaultdict(list)
    for rel, line_n, msg, code in errors:
        key = key_of(rel, code)
        if current[key] > baseline.get(key, 0):
            new_groups[f"{rel}:{line_n} [{code}]"].append(msg)

    # 每个 key 只报「超出基线」的那一条，避免同一文件同类错误刷屏
    reported: collections.Counter[str] = collections.Counter()
    for rel_line, msgs in new_groups.items():
        key = rel_line.split(":")[0] + "|" + rel_line.rsplit("[", 1)[1].rstrip("]")
        if reported[key] < current[key] - baseline.get(key, 0):
            reported[key] += 1
            print(f"  {rel_line}  {msgs[0]}")

    fixed = sum(max(0, baseline.get(k, 0) - n) for k, n in current.items())
    stale = sorted(k for k in baseline if k not in current)

    if new_groups:
        print(
            f"\n[FAIL] 新增 {sum(reported.values())} 个类型错误"
            f"（基线 {sum(baseline.values())} → 当前 {len(errors)}）。"
        )
        print("       要么修掉，要么说明为什么必须保留——不要用 --update 掩盖新增。")
        return 1

    print(f"[OK] 无新增类型错误（基线 {sum(baseline.values())}，当前 {len(errors)}）。")
    if fixed or stale:
        print(
            f"       可比基线再收缩 {fixed + len(stale)} 条"
            f"（已修 {fixed}，整组消失 {len(stale)}）——清完一批就跑 --update。"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
