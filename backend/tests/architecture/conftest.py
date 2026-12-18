"""架构断言专用 conftest：把 tests/conftest.py 的两个 autouse 夹具置空。

架构断言是纯 AST / 文件系统检查，不需要 PRISMCLAW_ROOT 隔离，也不触碰
memory_selector 状态；父 conftest 的夹具会在每个用例前 import 引擎并
force_reload settings，既慢又会让「引擎 import 坏了」污染架构闸门的结论。
同名夹具在子 conftest 中覆盖父级，属 pytest 标准覆盖机制。
"""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def reset_memory_selector_cooldown():
    """覆盖父 conftest 同名夹具：架构断言不触碰引擎全局状态。"""
    yield


@pytest.fixture(autouse=True)
def isolate_prismclaw_root():
    """覆盖父 conftest 同名夹具：架构断言不写盘、不读 settings。"""
    yield
