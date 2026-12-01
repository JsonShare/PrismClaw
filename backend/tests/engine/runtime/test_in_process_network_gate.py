"""进程内客户端的网络闸门。

历史 bug：``allow_net = getattr(..., True) or True`` 使结果恒为 True，
``PRISMCLAW_ALLOW_NET=false`` 的进程内客户端永远拦不住 http_post。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from prismclaw.engine.runtime.in_process_client import InProcessRuntimeClient


class _StubExecutor:
    def __init__(self, allow_net: bool) -> None:
        self._allow_net = allow_net


def _client_with(allow_net: bool, workspace_root: Path) -> InProcessRuntimeClient:
    client = InProcessRuntimeClient(workspace_root=str(workspace_root))
    stub = _StubExecutor(allow_net)
    # 直接替换取执行器的方法，验证闸门逻辑本身
    client._executor_for = lambda root: stub  # type: ignore[method-assign]
    return client


@pytest.mark.asyncio
async def test_http_post_denied_when_allow_net_false(tmp_path: Path) -> None:
    client = _client_with(False, tmp_path)
    result = await client.http_post("https://example.com")
    assert result.success is False
    assert result.error == "network_access_disabled"


@pytest.mark.asyncio
async def test_http_post_not_short_circuited_when_allow_net_true(tmp_path: Path) -> None:
    """allow_net=True 时不返回 network_access_disabled。

    真实网络请求会失败（无外网/无该域名），但错误不应是闸门拒绝——
    那说明 ``or True`` 之外的逻辑把两种错误搞混了。
    """
    client = _client_with(True, tmp_path)
    result = await client.http_post("http://127.0.0.1:1/nonexistent")
    assert result.error != "network_access_disabled"
