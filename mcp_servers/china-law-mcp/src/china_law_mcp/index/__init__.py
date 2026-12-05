"""中文全文索引：为 vendor 的 `search_index` 钩子提供实现。

vendor 的 `mcp_server.py` 只定义了钩子契约（`search_index = None`），
官方托管服务实现了但未开源。本包补上这一层，让 `search_law` 从
「全量 git grep」变成「索引召回 + 只读候选文件」。

模块划分：

* `tokenizer` —— bigram 切分（标点分段），决定召回精度
* `store`     —— SQLite FTS5 建库、查询、增量
* `hooks`     —— `LawIndex`，实现 vendor 契约
* `build`     —— 构建 CLI
"""

from __future__ import annotations

from .hooks import LawIndex
from .store import Store

__all__ = ["LawIndex", "Store"]
