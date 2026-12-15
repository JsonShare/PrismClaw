"""偏好段的兜底契约。

`~/.prismclaw/assets/PREFERENCES.md` 缺失或为空时，旧实现返回空串、整段消失，
于是「不用 emoji / 对比用表格 / 路径用围栏」这三条输出地板静默失效；
这种漂移不报错，只在人工评审时才看得见，因此必须有兜底并锁在测试里。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from prismclaw.engine.execution.request import system_prompt
from prismclaw.engine.execution.request.system_prompt import build_preferences_text


@pytest.fixture
def isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """把 ~ 指向空目录：真实用户档案不得影响断言。"""
    home = tmp_path / "home"
    (home / ".prismclaw" / "assets").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(system_prompt, "_PROFILE_CACHE", {})
    monkeypatch.setattr(system_prompt, "_MISSING_PROFILE_WARNED", set())
    return home


def _write_default(home: Path, text: str) -> None:
    (home / ".prismclaw" / "assets" / "PREFERENCES.md").write_text(text, encoding="utf-8")


def test_missing_file_falls_back_to_builtin_defaults(isolated_home: Path) -> None:
    text = build_preferences_text()
    assert text
    assert "<preferences>" in text
    for floor_rule in ("不用 emoji", "对比默认用表格", "围栏代码块"):
        assert floor_rule in text, f"兜底偏好缺少输出地板: {floor_rule}"


def test_empty_file_falls_back_to_builtin_defaults(isolated_home: Path) -> None:
    """空文件与缺失等价——两者都会让段内容为空。"""
    _write_default(isolated_home, "   \n<!-- 只有注释 -->\n")
    text = build_preferences_text()
    assert "不用 emoji" in text


def test_user_file_overrides_defaults(isolated_home: Path) -> None:
    _write_default(isolated_home, "- 格式：允许 emoji。\n")
    text = build_preferences_text()
    assert "允许 emoji" in text
    assert "对比默认用表格" not in text


def test_shipped_default_matches_repo_profile() -> None:
    """随包 PREFERENCES.md 与内置常量必须语义一致，否则两条路径给出不同人格。"""
    repo_profile = (
        Path(__file__).resolve().parents[3] / ".prismclaw" / "PREFERENCES.md"
    )
    if not repo_profile.is_file():
        pytest.skip("仓库内默认偏好文件不存在")
    shipped = repo_profile.read_text(encoding="utf-8")
    for rule in ("不用 emoji", "对比默认用表格", "围栏代码块"):
        assert rule in shipped
        assert rule in system_prompt._DEFAULT_PREFERENCES
