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
        # 结构化交付工具受技能白名单与审阅绑定约束；普通问答不会仅因
        # 专家模式包含工具面就获得交付义务。
        "submit_document_review",
        "submit_discussion_sheet",
    }
)
TEAM_LEAD_TOOLS = frozenset({"sub_agent", "subagent_control"})
DEFERRED_TEAM_TOOLS = frozenset({"team_create", "team_delete"})

__all__ = [
    "DEFERRED_TEAM_TOOLS",
    "EXPERT_MODE_TOOLS",
    "TEAM_LEAD_TOOLS",
]
