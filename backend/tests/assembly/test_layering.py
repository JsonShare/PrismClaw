"""装配层（assembly）禁止反向依赖 app 层的架构约束回归测试（A.6）。

五层单向依赖：app(L4) → assembly(L3) → runtime(L2) → engine(L1) → schema(L0)。
``prismclaw.app`` 的 import 一旦出现在 assembly 源码中即为违规（含 TYPE_CHECKING 块）。
"""

from __future__ import annotations

import re
from pathlib import Path

_ASSEMBLY_DIR = Path(__file__).resolve().parents[2] / "src" / "prismclaw" / "assembly"
_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+prismclaw\.app\b")


def test_assembly_has_no_app_layer_imports() -> None:
    violations: list[str] = []
    for path in sorted(_ASSEMBLY_DIR.rglob("*.py")):
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if _IMPORT_RE.match(line):
                violations.append(f"{path.relative_to(_ASSEMBLY_DIR)}:{lineno}: {line.strip()}")
    assert violations == [], "assembly 层禁止 import prismclaw.app：\n" + "\n".join(violations)
