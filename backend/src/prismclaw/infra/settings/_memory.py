from __future__ import annotations

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class MemorySettings(BaseSettings):
    l1_max_entries: int = 30
    l1_max_chars: int = 3000
    l1_ttl_seconds: int = 2_592_000  # 30 days
    search_l2_quota: int = 3
    search_l3_quota: int = 2
    archive_max_results: int = 5
    archive_min_similarity: float = 0.5
    archive_enabled: bool = True
    # 意图偏置（context_router 动态配额）：key 为意图×目标维度，value 为加项。
    # 仅覆盖 prefers_tooling / requires_grounding 两维。
    intent_bias: dict[str, int] = Field(
        default_factory=lambda: {
            "prefers_tooling_l3": 3,
            "prefers_tooling_l2": -1,
            "prefers_tooling_archive": -1,
            "requires_grounding_l2": 3,
            "requires_grounding_archive": 2,
            "requires_grounding_l3": -1,
        }
    )
    # 检索归因：注入记账 + use_count 回写 + 验证信号。
    attribution_enabled: bool = Field(False)
    # 记忆写入仲裁网关。off = 直写 store；shadow = 只仲裁并审计（行为不变）；
    # active = 仲裁并执行裁决。
    gateway_mode: Literal["off", "shadow", "active"] = Field("off")
    # SUPERSEDE stays shadow-gated until decision gate 2 (manual sampling
    # >=80% correct); when False a SUPERSEDE verdict degrades to ADD.
    gateway_supersede_active: bool = Field(False)
    gateway_neighbor_limit: int = Field(3)
    # 检索排序 v2：乘性复合分（位次归一化的相关性 × 衰减 × log 封顶的 use ×
    # 置信度），替代启发式选择器里的字典序元组键。
    ranking_v2_enabled: bool = Field(False)
    # Decay uncertainty period: compute-and-record only (counterfactual
    # ordering in metrics/logs), ranking unchanged until manually released.
    ranking_decay_apply: bool = Field(False)
    # Abstention: shadow records "would have abstained" in metrics; hard
    # (empty selection) only after gate-3 baseline (>=1000 injections).
    abstention_hard_enabled: bool = Field(False)
    abstention_score_threshold: float = Field(0.1)
    # scope 路由：agent 作用域条目不走默认检索路径（专属通道尚未实现）。
    # 写入期打标始终进行，这里只管读侧是否强制。
    # agent scope only appears when gateway arbitration lets the LLM refine
    # the deterministic default (engine/memory/gateway.py).
    scope_routing_enabled: bool = Field(False)
    # E1: 记忆写入前安全拦截器（不可见 Unicode 隐写扫描 + 注入检测 + DLP 脱敏）。
    # notary=None 时 store() 零开销。
    notary_enabled: bool = Field(False)
    # E3: 遗忘经济学预算。0=关闭（默认），>0 时 active 条目超过此数触发降级。
    memory_forgetting_budget_entries: int = Field(0)
    # E5: 记忆图谱关系。graph_enabled 控制边存储和遍历。
    memory_graph_enabled: bool = Field(False)

    model_config = SettingsConfigDict(env_prefix="PRISMCLAW_MEMORY_")


class CuratorSettings(BaseSettings):
    """Curator 生命周期管理配置。"""

    enabled: bool = True
    check_interval_seconds: int = Field(3600)
    interval_seconds: int = Field(604800)
    stale_after_days: int = Field(30)
    archive_after_days: int = Field(90)

    graduation_enabled: bool = Field(True)
    graduation_mode: str = Field("template")
    graduation_model: str | None = Field(None)
    promotion_min_use_count: int = Field(5)
    promotion_min_days: int = Field(7)

    llm_review_enabled: bool = Field(False)
    llm_review_model: str | None = Field(None)
    llm_review_interval_seconds: int = Field(1209600)
    llm_review_actions: list[str] = Field(default_factory=lambda: ["promote"])
    llm_review_max_batch: int = Field(20)

    model_config = SettingsConfigDict(
        env_prefix="PRISMCLAW_CURATOR_",
        populate_by_name=True,
        extra="ignore",
    )
