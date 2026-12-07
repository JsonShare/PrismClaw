"""模型可见路径的单一折叠入口。

模型只需认识虚拟前缀（``inbox/``、``context_blocks/``、``tool_results/``、
``outbox/``、``project/.work/``），不需要看到宿主绝对路径或 60+ 字符的
``sessions/<sid>/`` 目录名。把长路径塞进提示词既浪费 token，又会让模型
照抄物理路径导致解析失败。

本模块是 ``to_model_path`` 的唯一实现；engine 层与 schema 层都从这里导入。
"""

from __future__ import annotations

from pathlib import Path

SESSION_VISIBLE_DIRS = frozenset({"inbox", "outbox", "context_blocks", "tool_results"})


def to_model_path(path: str) -> str:
    """把物理/绝对路径折叠成模型可解析的虚拟路径。

    - ``sessions/<sid>/{inbox,outbox,context_blocks,tool_results}/...`` → 从可见目录起
    - ``.work/...`` → ``project/.work/...``
    - 其余路径原样返回

    与旧实现的区别：不再要求 ``sessions`` 位于首段，因此绝对路径也能折叠。
    """
    parts = Path(path).parts
    for i, part in enumerate(parts):
        if part == "sessions" and i + 2 < len(parts) and parts[i + 2] in SESSION_VISIBLE_DIRS:
            return Path(*parts[i + 2 :]).as_posix()
    for i, part in enumerate(parts):
        if part == ".work":
            return Path("project", *parts[i:]).as_posix()
    return path
