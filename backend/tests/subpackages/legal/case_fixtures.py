"""案件看板测试共享常量与文件级辅助（无夹具逻辑；夹具在 conftest.py）。

路径隔离由根 conftest 的 `isolate_prismclaw_root` 保证：settings.workspaces.default
指向临时目录，`resolve_user_root` 永远不碰真实用户目录。
"""

from __future__ import annotations

import json
from typing import Any

from prismclaw.infra.workspace_paths import resolve_user_root

USER = "tester"
CASE = "case-3f9a2c1b"


def read_envelope(case_id: str) -> dict[str, Any]:
    """直读信封 JSON（测试断言用；只读不写）。"""
    meta = resolve_user_root(USER) / case_id / "workbench-data.json"
    return json.loads(meta.read_text(encoding="utf-8"))


def write_envelope(case_id: str, raw: dict[str, Any]) -> None:
    """直写信封 JSON——仅用于测试前置数据（如旧信封残留字段），不测写路径本身。"""
    meta = resolve_user_root(USER) / case_id / "workbench-data.json"
    meta.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
