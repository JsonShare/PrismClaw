"""专家包清单与变量替换子包。

ExpertManifest 数据形状已迁至 prismclaw.schema.services.experts，本包不再 re-export。
"""

from prismclaw.engine.experts.manifest.manifest import (
    parse_manifest,
)
from prismclaw.engine.experts.manifest.substitution import (
    PRISMCLAW_PLUGIN_DATA,
    PRISMCLAW_PLUGIN_ROOT,
    PRISMCLAW_USER_HOME,
    SKILL_DIR,
    build_expert_variables,
    substitute_variables,
)

__all__ = [
    "PRISMCLAW_PLUGIN_DATA",
    "PRISMCLAW_PLUGIN_ROOT",
    "PRISMCLAW_USER_HOME",
    "SKILL_DIR",
    "build_expert_variables",
    "parse_manifest",
    "substitute_variables",
]
