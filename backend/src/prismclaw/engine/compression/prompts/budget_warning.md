<!--
  budget_warning.md

  上下文预算收敛提示。当 token_usage / effective_window 超过
  SoftBudgetConfig.warning_ratio（默认 0.9）时注入系统消息。
  超过 terminate_ratio（默认 0.95）时触发收尾动作（强制结束回合）。

  本模板渲染 {ratio} 占位符，由
  prismclaw.engine.compression._soft_budget.render_budget_warning
  负责替换（渲染前会剥离本注释块，注释不会进入模型上下文）；
  若改用自定义路径，新文件必须包含同一个 {ratio} 记号。
  运维可通过 CompactionConfig.soft_budget.warning_template 覆盖。

  强度：advisory——只建议收敛，不声称工具被禁用（工具冻结由预算策略
  在最后一轮单独执行并配 imperative 文案）。
-->

<system_directive scope="context_advisory">
上下文窗口已使用 {ratio:.0%}，可继续追加的对话与工具历史正在变少。

优先收敛：不要开启新的探索方向，先交付已有证据支持的结论；确有必要时只补齐关键证据。
直接回答用户最初的问题；未覆盖的部分如实列出，不要解释中断原因。
</system_directive>
