"""测试共享工具：专家包动态发现 + approved 清单读取。

唯一扫描实现——conftest fixture、schema.discover_packages、audit 脚本共用此模块，
避免三份实现三种边界行为。

设计原则：
- 磁盘推导只做遍历，成员资格由 approved_packages.json 守等值断言（双向 ==）。
- 畸形 manifest 即 fail-fast，不静默跳过。
- 返回不可变快照（MappingProxyType），防 session fixture 泄漏。
"""
from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType
from typing import Mapping

BACKEND = Path(__file__).resolve().parents[1]
EXPERTS_ROOT = BACKEND / ".prismclaw" / "experts"
APPROVED_PATH = BACKEND / "approved_packages.json"


class PackageInfo:
    """单个专家包的基本信息（不可变）。"""

    __slots__ = ("name", "path", "expert_type", "category_id", "category_name")

    def __init__(self, name: str, path: Path, expert_type: str,
                 category_id: str, category_name: str):
        self.name = name
        self.path = path
        self.expert_type = expert_type
        self.category_id = category_id
        self.category_name = category_name

    @property
    def is_team(self) -> bool:
        return self.expert_type == "team"

    def __repr__(self) -> str:
        return f"PackageInfo({self.name!r}, {self.expert_type!r}, {self.category_id!r})"


def discover_packages(experts_root: Path | None = None) -> Mapping[str, PackageInfo]:
    """扫描 experts/ 下所有合法专家包，返回不可变快照。

    只认 ``*/.plugin/plugin.json``；畸形 manifest 直接抛异常（fail-fast）。
    """
    root = experts_root or EXPERTS_ROOT
    result: dict[str, PackageInfo] = {}
    for pkg_dir in sorted(root.iterdir()):
        if not pkg_dir.is_dir():
            continue
        manifest_path = pkg_dir / ".plugin" / "plugin.json"
        if not manifest_path.exists():
            continue  # 无 manifest 的目录不是专家包（如 __pycache__）
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RuntimeError(f"畸形 manifest: {manifest_path}: {exc}") from exc
        name = raw.get("name")
        if not name:
            raise RuntimeError(f"manifest 缺 name 字段: {manifest_path}")
        if name != pkg_dir.name:
            raise RuntimeError(f"manifest name({name}) != 目录名({pkg_dir.name}): {manifest_path}")
        info = PackageInfo(
            name=name,
            path=pkg_dir,
            expert_type=raw.get("expertType", "agent"),
            category_id=raw.get("categoryId", ""),
            category_name=raw.get("categoryName", ""),
        )
        result[name] = info
    return MappingProxyType(result)


def load_approved() -> dict[str, list[str]]:
    """读取 approved_packages.json（唯一事实源）。"""
    return json.loads(APPROVED_PATH.read_text(encoding="utf-8"))


def approved_names(approved: dict[str, list[str]] | None = None) -> set[str]:
    """返回所有批准的包名集合。"""
    a = approved or load_approved()
    return set(a.get("law_agents", [])) | set(a.get("law_teams", [])) \
        | set(a.get("medical_agents", [])) | set(a.get("medical_teams", []))


def law_names(approved: dict[str, list[str]] | None = None) -> set[str]:
    """返回法律域批准包名集合。"""
    a = approved or load_approved()
    return set(a.get("law_agents", [])) | set(a.get("law_teams", []))
