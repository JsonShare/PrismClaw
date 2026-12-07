"""专家模式的内置工具面集合；MCP 工具不参与这些白名单。"""

EXPERT_MODE_TOOLS = frozenset(
    {
        "read",
        "write",
        "edit",
        "glob",
        "grep",
        "bash",
        "todo_write",
        "present_files",
        "ask_user_question",
        "activate_skill",
        "skill_search",
        "tool_search",
        # 记忆是基础能力，不属于某个专家包的专有能力：专家会话同样会注入
        # <memory_index>，不给工具就等于给了一份读不到的清单。
        "memory",
        # 交付型技能的唯一结论入口。它是 builtin 工具，对所有专家可见；
        # 是否调用由技能声明的交付契约决定，这里不判断业务语义。
        "submit_review_findings",
    }
)
TEAM_LEAD_TOOLS = frozenset({"sub_agent", "subagent_control"})
DEFERRED_TEAM_TOOLS = frozenset({"team_create", "team_delete"})

__all__ = [
    "DEFERRED_TEAM_TOOLS",
    "EXPERT_MODE_TOOLS",
    "TEAM_LEAD_TOOLS",
]
