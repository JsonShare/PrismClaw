from __future__ import annotations

import sys
from pathlib import Path

# 测试从仓库任意 cwd 运行都能导入 src 布局的包
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
