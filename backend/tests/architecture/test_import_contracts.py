"""架构断言闸门（P1-D）：import-linter 合同之外的机器化红线。

纯 AST / 文件系统检查，不 import 任何被检代码，单跑秒级。四段断言：

1. C3 符号级：legal 知识库 API 对 ``prismclaw.app`` 的 import 只允许
   ``from prismclaw.app.auth.auth import get_current_user`` 一条精确符号；
2. TC-only：``schema/`` 对 ``prismclaw.infra`` 的 import 只准出现在
   ``if TYPE_CHECKING:`` 块内（schema 是 L0，对 infra 仅允许类型标注依赖）；
3. 顶层包清单：``src/prismclaw/`` 顶层目录必须恰好等于已记账集合，
   新增顶层包须先更新架构图（docs/）与本清单；
4. ignore 只减不增：pyproject 的 ignored_imports 必须是
   frozen_ignores.json 快照的子集——「修完删 ignore」永远绿，「偷加 ignore」红。

失败信息一律指明文件与修复指引。
"""

from __future__ import annotations

import ast
import json
import tomllib
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[2]
PRISMCLAW_DIR = BACKEND_ROOT / "src" / "prismclaw"
SCHEMA_DIR = PRISMCLAW_DIR / "schema"
LEGAL_KB_API = BACKEND_ROOT / "src" / "subpackages" / "legal" / "api" / "knowledge.py"
FROZEN_IGNORES = Path(__file__).resolve().parent / "frozen_ignores.json"

# 已记账的顶层包集合（与 docs/ 架构图一一对应）；deploy/ 是纯 SQL 资产目录，单独断言。
ACCOUNTED_PACKAGES = frozenset(
    {
        "app",
        "assembly",
        "runtime",
        "engine",
        "schema",
        "infra",
        "persistence",
        "lib",
        "token_counting",
    }
)

# C3 豁免的唯一精确符号（对应 c3-domain-no-core-upper 的存量 ignore 对）。
ALLOWED_APP_IMPORT = ("prismclaw.app.auth.auth", "get_current_user")


def _rel(path: Path) -> str:
    return str(path.relative_to(BACKEND_ROOT))


def test_legal_kb_app_import_is_exact_symbol():
    """C3 符号级：knowledge.py 对 prismclaw.app 只准 import get_current_user 一个符号。"""
    tree = ast.parse(LEGAL_KB_API.read_text(encoding="utf-8"), filename=str(LEGAL_KB_API))
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "prismclaw.app" or module.startswith("prismclaw.app."):
                for alias in node.names:
                    if (module, alias.name) != ALLOWED_APP_IMPORT or alias.asname is not None:
                        violations.append(
                            f"  {_rel(LEGAL_KB_API)}:{node.lineno} from {module} import "
                            f"{alias.name}" + (f" as {alias.asname}" if alias.asname else "")
                        )
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "prismclaw.app" or alias.name.startswith("prismclaw.app."):
                    violations.append(f"  {_rel(LEGAL_KB_API)}:{node.lineno} import {alias.name}")
    assert not violations, (
        "C3 符号级越界：legal 知识库对 prismclaw.app 的 import 只允许 "
        "from prismclaw.app.auth.auth import get_current_user（精确符号，不带 as），"
        "以下 import 必须删除或改走 DomainBundle / schema 协议注入：\n" + "\n".join(violations)
    )


def _infra_imports_outside_type_checking(path: Path) -> list[str]:
    """收集一个 py 文件里位于 if TYPE_CHECKING: 块外的 prismclaw.infra import。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    violations: list[str] = []

    def is_type_checking_test(test: ast.AST) -> bool:
        return isinstance(test, ast.Name) and test.id == "TYPE_CHECKING"

    def visit(node: ast.AST, in_type_checking: bool) -> None:
        if isinstance(node, ast.If):
            tc = in_type_checking or is_type_checking_test(node.test)
            for child in node.body:
                visit(child, tc)
            # else / elif 分支不受 if TYPE_CHECKING: 豁免保护
            for child in node.orelse:
                visit(child, in_type_checking)
            return
        if isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if module == "prismclaw.infra" or module.startswith("prismclaw.infra."):
                if not in_type_checking:
                    names = ", ".join(a.name for a in node.names)
                    violations.append(f"  {_rel(path)}:{node.lineno} from {module} import {names}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "prismclaw.infra" or alias.name.startswith("prismclaw.infra."):
                    if not in_type_checking:
                        violations.append(f"  {_rel(path)}:{node.lineno} import {alias.name}")
        for child in ast.iter_child_nodes(node):
            visit(child, in_type_checking)

    visit(tree, False)
    return violations


def test_schema_infra_imports_are_type_checking_only():
    """TC-only：schema 对 prismclaw.infra 的 import 只准出现在 if TYPE_CHECKING: 块内。"""
    violations: list[str] = []
    for path in sorted(SCHEMA_DIR.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        violations.extend(_infra_imports_outside_type_checking(path))
    assert not violations, (
        "TC-only 违规：schema(L0) 对 prismclaw.infra 只允许类型标注依赖，"
        "所有 infra import 必须放进 if TYPE_CHECKING: 块内；以下 import 在块外：\n"
        + "\n".join(violations)
    )


def test_top_level_packages_match_ledger():
    """顶层包清单：src/prismclaw/ 顶层目录恰好等于已记账集合；deploy/ 单独断言存在且无 .py。"""
    # deploy/ 是纯 SQL 资产目录，不参与包集合比较（见下方单独断言）
    top_dirs = {
        p.name
        for p in PRISMCLAW_DIR.iterdir()
        if p.is_dir() and p.name not in {"__pycache__", "deploy"}
    }
    extra = sorted(top_dirs - ACCOUNTED_PACKAGES)
    missing = sorted(ACCOUNTED_PACKAGES - top_dirs)
    assert not extra and not missing, (
        "顶层包清单漂移："
        f"多出 {extra or '无'}，少掉 {missing or '无'}。"
        "新增/删除顶层包须先更新架构图（docs/）与本清单（ACCOUNTED_PACKAGES）后才可落地。"
    )
    deploy_dir = PRISMCLAW_DIR / "deploy"
    assert deploy_dir.is_dir(), (
        f"{_rel(deploy_dir)} 是 SQL 资产目录（deploy/sql），必须存在；"
        "删除它之前先迁移全部 SQL 资产并更新架构图。"
    )
    py_in_deploy = [str(p.relative_to(BACKEND_ROOT)) for p in deploy_dir.rglob("*.py")]
    assert not py_in_deploy, (
        f"{_rel(deploy_dir)} 是纯 SQL 资产目录，不允许放 Python 模块；"
        f"以下 .py 必须搬走（建议挪进所属分层包）：{py_in_deploy}"
    )


def test_ignored_imports_do_not_grow():
    """ignore 只减不增：当前 ignored_imports 必须是 frozen_ignores.json 快照的子集。"""
    frozen: dict[str, list[str]] = json.loads(FROZEN_IGNORES.read_text(encoding="utf-8"))
    config = tomllib.loads((BACKEND_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    contracts = config["tool"]["importlinter"]["contracts"]
    problems: list[str] = []
    for contract in contracts:
        name = contract["name"]
        current = list(contract.get("ignored_imports", []))
        allowed = set(frozen.get(name, []))
        grown = [entry for entry in current if entry not in allowed]
        if grown:
            problems.append(f"  [{name}] 新增 ignore：" + "；".join(grown))
    assert not problems, (
        "ignore 只减不增（P1-D-2）：以下 ignored_imports 不在 frozen_ignores.json 快照内：\n"
        + "\n".join(problems)
        + "\n新增 ignore 必须先归类理由并更新快照；修复完成后删除 ignore 不需要改快照。"
    )
