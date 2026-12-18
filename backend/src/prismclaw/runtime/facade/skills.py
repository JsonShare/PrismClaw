"""skills 门面 — 技能扩展管理与会话技能选择的 app 侧统一再导出。"""

from prismclaw.engine.execution.capabilities.extension_manager import (
    ExtensionManager as ExtensionManager,
)
from prismclaw.engine.execution.skills.selection import (
    replace_session_skill_selection as replace_session_skill_selection,
)
