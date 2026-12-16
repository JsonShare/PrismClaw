from __future__ import annotations

import logging
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


class WorkspaceConfig(BaseModel):
    workspaces: dict[str, str] = Field(default_factory=lambda: {"default": "."})

    def resolve_path(self, workspace_id: str) -> Path:
        raw = self.workspaces.get(workspace_id) or self.workspaces.get("default", ".")
        return Path(raw).expanduser().resolve()


class TimeoutConfig(BaseModel):
    idle_seconds: float = Field(
        default=180.0,
        description="Max time with no LLM stream progress before aborting. 0 disables.",
    )
    tool_seconds: float = Field(
        default=120.0,
        description=(
            "Default per-tool execution cap when tool does not declare its own. 0 disables."
        ),
    )


class RetryConfig(BaseModel):
    reasoning_only_limit: int = Field(
        default=2,
        description="Max retries when assistant returns only reasoning content. 0 disables.",
    )
    empty_response_limit: int = Field(
        default=1,
        description="Max retries when assistant returns empty content. 0 disables.",
    )


# ────────────────────────── Feature flags (kill switches) ──────────────────────────
#
# Each WP has a default-on kill switch so operators can disable a
# behavior change without code changes (and so the "flag off == old
# behavior" verification criterion in the plan is enforceable).
FLAG_AUTOCOMPACT_BREAKER_DEFAULT = True
FLAG_SOFT_BUDGET_DEFAULT = True


class CompactionSafetyConfig(BaseModel):
    """压缩治理的两个 kill switch。

    这里**只有开关，没有阈值**（INV13/D30）：熔断阈值、软预算比例、告警正文
    都是算法与产品语义的一部分，收在 ``context_constants``；留成配置只会制造
    「代码默认值 vs 配置默认值」两个真值源。

    只保留 kill switch 的理由很窄但成立：线上出问题时，运维需要在**不改代码、
    不重启**的前提下把某条自动行为关掉；而"阈值调成 0.92"不是应急手段。
    """

    model_config = {"populate_by_name": True, "extra": "forbid"}

    enable_autocompact_breaker: bool = Field(
        default=FLAG_AUTOCOMPACT_BREAKER_DEFAULT,
        description=(
            "Kill switch. Default on. When False, the consecutive-failure breaker "
            "is not enforced and compaction is retried indefinitely."
        ),
    )
    enable_soft_budget: bool = Field(
        default=FLAG_SOFT_BUDGET_DEFAULT,
        description=(
            "Kill switch. Default on. When False, soft-budget warnings are not "
            "injected and the terminate ratio does not force a turn to wrap."
        ),
    )


class CompactionConfig(BaseModel):
    """压缩配置面：四个真开关（INV13 / D30，对齐 ``docs/context-layout-design.md`` §2.1）。

    ``model`` 与 ``timeout_seconds`` 是外部约束（调哪个模型、等多久），
    ``safety`` 下两个是 kill switch；**其余全部不进配置**：

    - 几何量（保留最近段、结果区上界）由 ``ResolvedBudget`` 按激活模型窗口派生；
    - 算法形状（预测轮数、冷却条目数、熔断次数、分块比例、PTL 保留量）是常量；
    - 提示词正文随包发布，见 ``engine/compression/prompts/``。

    上一版这里有 9 个顶层键 + 6 个子模型。那些键几乎全部只被一处代码读取、
    没有一个部署改过，却让「换一个窗口更小的模型」这件事需要同步改配置——
    这正是 §3.3 要消灭的形态。
    """

    model_config = {"populate_by_name": True, "extra": "forbid"}

    model: str | None = Field(
        default=None,
        description=(
            "摘要器模型覆盖——只影响历史摘要那次 LLM 调用；None 表示沿用主对话模型。"
            "主回合的窗口与工具结果区预算只按本轮主对话模型推导，不读此键"
            "（换摘要模型不得改变主回合的上下文几何）。"
        ),
    )
    timeout_seconds: float = Field(
        default=900.0,
        description=(
            "Wall-clock safety timeout for a single compaction attempt. Crossing it aborts the "
            "summarizer call and returns a failed CompactResult instead of blocking the turn."
        ),
    )
    safety: CompactionSafetyConfig = Field(
        default_factory=lambda: CompactionSafetyConfig(),
        description="压缩自动行为的两个 kill switch。",
    )


class CompletionControlConfig(BaseModel):
    """后台交付对账配置；修复与预算策略由内核统一派生。"""

    job_settle_seconds: float = Field(
        default=5.0,
        ge=0,
        le=30,
        description="模型停手时等待已观察后台写入收尾的上限；0 表示只查询一次。",
    )
    job_query_timeout_seconds: float = Field(
        default=2.0,
        ge=0.1,
        le=10,
        description="单次 runtime job 状态查询/确认的超时。",
    )


class StuckConfig(BaseModel):
    """卡死检测配置（doom-loop 签名冻结）。"""

    signature_warn: int = Field(
        default=3,
        description=(
            "同一工具调用签名（含结果指纹）连续重复达到此值时触发 soft warn；"
            "超过此值注入结构化纠正；达到 2× 时冻结该签名（钳制在 12 条历史窗口内）。"
            "0 禁用整条阶梯。"
        ),
    )


class RunLoopTuningConfig(BaseModel):
    search_intent_tools: list[str] = Field(
        default_factory=lambda: ["web-search-mcp__search", "web-search-mcp__fetch"],
        description="Tool names treated as search/fetch intent for wrapping-phase freeze.",
    )
    stuck: StuckConfig = Field(
        default_factory=StuckConfig,
        description="Doom-loop signature freeze thresholds.",
    )

    # run 级终态唯一由 CompletionKernel 裁决（预算 / 完成契约 / 恢复熔断）。
    # 工具循环阶梯（doom-loop 签名冻结）只产引导，不终止。
    # recovery_chain_limit 是 RecoveryPolicy 的恢复熔断上限。
    recovery_chain_limit: int = Field(
        default=3,
        description="Max consecutive recovery turns before fatal.",
    )


class ContextConfig(BaseModel):
    """上下文组装与压缩配置（agent.context 块）。

    预算面零配置（v5.2/INV12）：窗口、预留、分区、档位全部由激活模型的
    capabilities 与 ``zone_budget`` 推导，不存在可写数值键。``extra="forbid"``
    使任何试图经 ``agent.context`` 写入预算数值的配置在启动时直接失败，
    而不是被静默忽略。
    """

    model_config = {"populate_by_name": True, "extra": "forbid"}

    compaction: CompactionConfig = Field(default_factory=CompactionConfig)


class VisionConfig(BaseModel):
    model_config = {"populate_by_name": True}

    model: str = "Qwen3-VL-30B-A3B-Instruct"
    api_key: str = ""
    base_url: str = "http://211.157.155.210:8006/v1"
    timeout_seconds: int = Field(90, gt=0)
    # 单张内联图片的 token 估算（进入 ratio A_eff 的 image_tokens 扣除项）。
    tokens_per_image: int = Field(1024, ge=0)
    # 单轮可内联进主模型的图片上限；超过的画片按现状落盘逻辑不变。
    max_images_inline: int = Field(4, ge=0)


class CuratorConfig(BaseModel):
    """Curator lifecycle management config."""

    model_config = {"populate_by_name": True}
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


class DreamConfig(BaseModel):
    """Dream consolidation config."""

    model_config = {"populate_by_name": True}
    enabled: bool = True
    idle_check_interval_seconds: int = Field(300)
    idle_threshold_seconds: int = Field(1800)
    nightly_check_interval_seconds: int = Field(1800)
    nightly_timezone: str = Field("local")
    nightly_start_hour_local: int = Field(1)
    nightly_end_hour_local: int = Field(5)
    nightly_catch_up_grace_minutes: int = Field(90)
    nightly_max_sessions: int = Field(10)
    multi_worker_scan_policy: str = Field("leader_only")
    publish_channel: str | None = Field(None)
    memory_publish_channel: str | None = Field(None)
    artifact_publish_channel: str | None = Field(None)
    canary_rollout_percentage: int = Field(0)
    canary_rollout_salt: str = Field("dream-canary")
    shadow_publish_enabled: bool = Field(False)
    shadow_memory_publish_enabled: bool | None = Field(None)
    shadow_artifact_publish_enabled: bool | None = Field(None)
    tiers_enabled: bool = Field(False)
    contest_exit_days: int = Field(30)
    deep_merge_min_positive: int = Field(1)
    correction_learning_enabled: bool = Field(False)


class AffinityConfig(BaseModel):
    """Session affinity config."""

    model_config = {"populate_by_name": True}
    enabled: bool = False
    ttl_seconds: int = 300
    heartbeat_interval: int = 30
    stale_threshold: int = 90
    forward_prefix: str = "prismclaw:forward:"
    renewal_interval: int = 60


class EvolutionConfig(BaseModel):
    model_config = {"populate_by_name": True}

    enabled: bool = True
    extraction_model: str | None = None
    max_candidates: int = 100
    min_tool_calls_for_extraction: int = Field(2)
    dedup_overlap_threshold: float = 0.6
    max_sops_per_extraction: int = 5
    description_max_chars: int = 150
    procedure_max_chars: int = 5000
    curator: CuratorConfig = Field(default_factory=CuratorConfig)
    dream: DreamConfig = Field(default_factory=DreamConfig)


class SubAgentConfig(BaseModel):
    model_config = {"populate_by_name": True}

    enabled: bool = True
    max_depth: int = 1
    max_subagent_depth: int = 3
    # 静态发现链（repo/assets 管控，绝对 home 路径，与 SubAgentSettings.asset_subagents_dir 对齐）
    asset_subagents_dir: str = "~/.prismclaw/assets/agents"
    default_max_turns: int = 30
    default_timeout_seconds: float = 300.0
    max_parallel_per_turn: int = Field(5, ge=1, le=20)


class SandboxNetworkRule(BaseModel):
    """Sandbox default network access rules."""

    model_config = {"populate_by_name": True}
    allowed_domains: list[str] = Field(default_factory=list)
    denied_domains: list[str] = Field(
        default_factory=lambda: ["169.254.169.254"],
    )


class SandboxConfig(BaseModel):
    model_config = {"populate_by_name": True}
    enforce: bool = True
    default_network: SandboxNetworkRule = Field(default_factory=SandboxNetworkRule)
    default_env_allowlist: list[str] = Field(default_factory=list)


class ProviderModelSpecEntry(BaseModel):
    model_config = {"populate_by_name": True}

    context_window: int | None = None
    max_output_tokens: int | None = None


class ProviderModelSpecs(BaseModel):
    model_config = {"populate_by_name": True}

    providers: dict[str, dict[str, ProviderModelSpecEntry]] = Field(default_factory=dict)


class RunBudgetConfig(BaseModel):
    """单次 run 的资源上限。

    steps / tool_calls 是硬上限；soft_s 只触发收尾信号，hard_s 才终止。
    派生值（reserve_s / cap_s / converge_tools）不配置，由运行时按
    hard_s 与 tool_calls 计算。
    """

    steps: int = Field(default=50, ge=1, description="Max LLM steps (stream_llm calls) per run.")
    tool_calls: int = Field(
        default=24,
        ge=1,
        description="Max tool-call attempts (parallel N counts as N; denied included).",
    )
    soft_s: float = Field(
        default=300.0, ge=0.0, description="Wall-clock soft deadline (wrap-up signal only)."
    )
    hard_s: float = Field(
        default=600.0, ge=0.0, description="Wall-clock hard deadline (termination)."
    )


class AgentRunConfig(BaseModel):
    budget: RunBudgetConfig = Field(
        default_factory=RunBudgetConfig,
        description="Per-run resource caps (steps / tool_calls / soft_s / hard_s).",
    )
    tool_mutation_policy: Literal["append_only", "frozen", "unbounded"] = Field(
        default="append_only",
        description=(
            "工具数组变更策略：append_only 顺序稳定+只追加（保护好前缀缓存）；"
            "frozen 需预枚举全部能力；unbounded 放弃缓存红利。"
        ),
    )
    context: ContextConfig = Field(default_factory=ContextConfig)

    timeouts: TimeoutConfig = Field(default_factory=TimeoutConfig)
    retry: RetryConfig = Field(default_factory=RetryConfig)
    run_loop: RunLoopTuningConfig = Field(default_factory=RunLoopTuningConfig)
    control: CompletionControlConfig = Field(default_factory=CompletionControlConfig)

    vision: VisionConfig = Field(default_factory=VisionConfig)
    evolution: EvolutionConfig = Field(default_factory=EvolutionConfig)
    subagent: SubAgentConfig = Field(default_factory=SubAgentConfig)
    sandbox: SandboxConfig = Field(default_factory=SandboxConfig)
    affinity: AffinityConfig = Field(default_factory=AffinityConfig)
    provider_specs: ProviderModelSpecs = Field(default_factory=ProviderModelSpecs)

    model_config = {"populate_by_name": True}
