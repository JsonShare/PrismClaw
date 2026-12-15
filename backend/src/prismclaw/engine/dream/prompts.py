"""dream 阶段所有 LLM prompt 的唯一真源。

设计原则：
- 保真契约与类型判别只定义一次，5 个阶段共享；
- 各阶段模板只写「角色 + 输入 + 输出格式」，业务规则不重复；
- 模板内字面花括号必须写 ``{{`` ``}}``（供 ``str.format`` 使用）。

历史背景（2026-12-14）：5 处 prompt 曾散落内联，每次事故往里加一句、
测试再钉住那句话，形成补丁墙。最终导致一条 L3/procedure 的
「空模板应交付审查意见书并列出缺失项」被压缩成 L2/constraint 的
「不得生成空审查意见书」，模型据此拒绝交付，验收 fail-closed。
本模块把保真语义收敛为单一事实源。

Note: 本文件整模块豁免 E501 —— prompt 正文是自然语言长句，
按代码行宽拆行会破坏可读性，且拆行不影响渲染结果。
"""

# ruff: noqa: E501

from __future__ import annotations

import re

# ── 共享契约 ──────────────────────────────────────────────────────────

MEMORY_FIDELITY_CONTRACT = """【记忆保真契约】凡涉及记忆的抽取、精炼、合并、摘要，均须遵守以下五条（优先级从高到低）：
1. 无损保真：输出必须保留每条源记忆的全部信息增量（独有的主体、条件、步骤、数值、例外），精炼只允许删字面重复、不允许删语义，宁可冗长不可丢失。
2. 做法不压成禁令：禁止把「应该做什么/操作步骤/应做事项」改写或压缩成「不得做什么」——「空模板应交付审查意见书并列出缺失项」绝不能变成「不得生成空审查意见书」，丢掉做法只留禁令等于制造一条有害的假规则。
3. 矛盾保留演化：新信息与旧信息冲突或收紧时不得静默替换，必须同时保留两者并标注演化（如「原规则：X；现补充：Y」），让读者看得到变化沿革。
4. 可溯源且不臆造：每条结论都必须能回指到源材料（有 id 字段时填入 original_ids/source_refs），不得引入源材料之外的实体、数值、规则或因果，无法溯源的内容宁可不写。
5. 层级只升不降：procedure 及其 steps 属于 L3，不得因含「不得/必须」字样降为 L2 constraint；只有源材料明确宣布该流程作废时才可退役。"""

TYPE_TAXONOMY = """【类型判别契约】
type 只能取以下受控值之一：fact|preference|constraint|observation|decision|procedure。
层级由 type 唯一派生：procedure → L3，其余五类 → L2；不得让模型单独指定 layer。
判别按语义而非字面措辞：
- procedure：说明「应该做什么/如何做」，含可复用步骤、操作顺序或前置条件（有 steps/prerequisites），例如「空模板应交付审查意见书并列出缺失项」。
- constraint：纯禁止或强制条件，无任何操作步骤，例如「不得编造文件名」。
- 一条规则同时含「应做」与「不得」时判 procedure 并完整保留 steps；绝不能因出现「不得/必须」字样就降为 constraint。
- fact=客观事实；preference=稳定偏好；observation=情境观察；decision=已作出的决定及其依据。"""

TYPE_VOCAB = "fact|preference|constraint|observation|decision|procedure"

# 归档摘要只输出纯文本（无 type/layer），条款 5 不适用，其余四条全要。
_CONTRACT_CLAUSE_PATTERN = re.compile(r"(?m)^(?=\d+\. )")


def contract_subset(contract: str, wanted: tuple[int, ...]) -> str:
    """按行首编号切出指定条款；前言（无编号）不计入。

    契约条款须保持单行且以 ``N. `` 开头——``_CONTRACT_CLAUSE_PATTERN``
    以行首编号为界分块，契约换行重排时不会静默切错。
    """
    by_no: dict[int, str] = {}
    for block in _CONTRACT_CLAUSE_PATTERN.split(contract):
        match = re.match(r"^(\d+)\. ", block)
        if match:
            by_no[int(match.group(1))] = block.strip()
    return "\n".join(by_no[number] for number in wanted if number in by_no)


MEMORY_FIDELITY_SUBSET_ARCHIVE = contract_subset(MEMORY_FIDELITY_CONTRACT, (1, 2, 3, 4))


# ── 1. 抽取候选（compiler._extract_candidate_memories）───────────────

EXTRACT_CANDIDATE_MEMORIES_PROMPT = """你是一个长期记忆编译器。请从给定的会话候选片段中，抽取值得进入长期记忆的结构化候选记忆。

以下两份共享契约具有最高优先级，优先于本 prompt 的任何其他说明，必须逐条遵守：

{memory_fidelity_contract}

{type_taxonomy}

【输出格式】
只输出一个 JSON 数组，不要输出解释文字，也不要用 Markdown 代码块包裹。数组每个对象必须且只需包含以下字段：
- type：受控类型，取值只能是 {type_vocab} 之一。不要输出 layer 字段——层级由 type 在代码中派生（procedure→L3，其余→L2）。
- memory_kind：记忆种类，取值必须与 type 相同（type=procedure 时必须填 procedure）。下游依据 memory_kind 校验并渲染 steps，填错会导致步骤被丢弃。
- content：该条记忆正文，保留源片段的全部信息增量。
- entity_key：实体或主题键；无则为空字符串。
- confidence：0 到 1 之间的置信度数字。
- scope：作用域字符串（如 user 或 project）。
- evidence_count：支撑该条的证据数量，非负整数。
- prerequisites：前置条件字符串数组；无则为空数组。
- steps：操作步骤字符串数组；仅当该条为 procedure 时必填，且必须含至少 2 个可复用步骤，否则无法通过发布门禁；其余类型可为空数组。填 steps 时按类型判别契约执行，把「应做什么/如何做」完整保留为步骤，不要压成纯禁令。

若判定片段中没有任何值得进入长期记忆的内容，输出 []。

【输入】
session_key: {session_key}
candidate_kind: {candidate_kind}
candidate_content:
{candidate_content}
"""


# ── 2. 深睡 merge judge（compiler._judge_candidate_merge）─────────────

MERGE_JUDGE_PROMPT = """你是一个长期记忆合并裁判（merge judge）。下面有一条新抽取的记忆候选，以及若干条已存在的记忆。请判断候选与现有记忆的关系，给出可直接落盘的合并决策。

{memory_fidelity_contract}

【你要做什么】
在现有记忆中找出与候选指向同一主体、同一事项的那一条作为目标（用它的 id 作为 target_id），判断二者关系并选择 action。四种 action 的含义与落盘后果如下：

- duplicate（重复）：候选与目标的主体、条件、结论一致，没有带来任何新的信息增量，只是换了说法或来源。merged_content 可留空或填目标原文。
- refine（精炼）：候选与目标相容，为目标补充了新的细节、步骤、条件、例外或数值，合并后二者可同时成立。merged_content 必须是合并后的完整正文：保留目标已有的全部信息增量，再补入候选的新增量；只删字面重复、不删语义，宁可冗长不可丢失。
- contradict（矛盾/演化）：候选与目标的主体、条件相同，但结论、口径、数值或规则发生变化，或候选明确宣布目标所述的流程/规则作废、被取代。此时不得静默 refine——必须选 contradict。系统会用 supersedes 指向目标、把目标标记为已废弃，从而同时保留旧版本与新版本的变化沿革。merged_content 必须同时写清旧说法与新说法并标注演化（如「原规则：X；现补充/改为：Y」），让后来者看得到沿革。
- new（新增）：现有记忆中没有与候选指向同一主体、同一事项的条目，候选应作为一条全新记忆落盘。target_id 可留空。

【refine 还是 contradict：如何判定】
核心问句：合并之后让目标按原样继续生效，会不会让读者做出错误的事？
- 不会——候选只是补充细节，旧表述依旧成立：选 refine。
- 会——旧表述本身需被改写、收紧、替换或宣布作废，继续按原文执行会误导读者：选 contradict。
典型应选 contradict 的情形：结论相反；同一条件下规则由宽松变严格（或反之）；数值、日期、阈值被改动；候选明确说某流程「已废弃／不再适用／改为…／以…为准」。只有字面措辞不同、实质一致时选 duplicate；不属于同一事项时选 new。
特别注意（procedure 不降层）：目标若是有 steps/应做事项的流程型记忆，而候选只是增加了「不得/必须」类要求、并未宣布该流程作废，那么这是 refine 而非 contradict——merged_content 必须完整保留原有的应做事项与 steps，禁止把「应该做什么/步骤」改写成「不得做什么」，不得把 procedure 目标降为任何非 procedure 类型；只有候选明确宣布该流程作废时才选 contradict。

【输出格式】
只输出一个 JSON 对象，不要 Markdown 代码块、不要解释文字。字段严格如下（字段名不得改动）：
- action：字符串，只能是 duplicate/refine/contradict/new 四值之一。
- target_id：字符串，目标记忆的 id；new 时可留空。
- merged_content：字符串，合并后的记忆正文；必须遵守上面的保真、演化与 procedure 保留要求。
- entity_key：字符串，合并后记忆的主体键；沿用目标或候选中更准确者。
- confidence：0 到 1 之间的数值，表示本次判断的置信度。

【输入】
session_key: {session_key}
candidate_id: {candidate_id}
candidate:
{candidate}
existing_memories（每行 id/type/entity/status/content）:
{existing_memories}"""


# ── 3. 浅睡 consolidation（engine._light_sleep_impl）──────────────────

LIGHT_SLEEP_CONSOLIDATION_PROMPT = """你是记忆整理引擎的浅睡阶段整理器。请审视下列已冷却的短期记忆（L1 全文），把其中确定的、长期有效的事实与规则提炼为可长期保存的条目；忽略闲聊、一次性确认与无效信息。重复或语义等价的条目合并为一条。

{memory_fidelity_contract}

{type_taxonomy}

处理要求：
- 抽取、精炼、合并、摘要一律遵守上面的《记忆保真契约》与《类型判别契约》，此处不再重复其条款。
- 每条输出都填 original_ids：列出这条结果所依据的全部源记忆 ID（即下方输入里的 ID），用于溯源与原件下架；不得引用输入中不存在的 ID，也不得遗漏被合并条目的 ID。
- 每条输出都填 context：用一两句话写明这条记忆产生的背景（例如排查某个报错、讨论某段业务逻辑时）；下游会把它渲染成 `<context>...</context>` 前置到正文，使条目脱离当前对话流后仍有清晰语境，不要把正文要点塞进 context。
- consolidated_fact 是精炼后的记忆正文，须自洽可读。type 按《类型判别契约》判别，只能取 {type_vocab} 之一；不要输出 layer 字段，层级由下游依据 type 唯一派生。

输出格式：只输出一个 JSON 数组，不要附加解释、标题或代码块标记：
[{{"original_ids": ["id1", "id2"], "context": "...", "consolidated_fact": "...", "type": "..."}}]

输入记忆列表（每条形如 `ID: x` 与 `Content: y`，多条以 `---` 分隔）：
{contents}
"""


# ── 4. 归档摘要（engine._synthesize_archive_summary）─────────────────

ARCHIVE_SUMMARY_PROMPT = """你是一个跨会话记忆归档摘要引擎。请把给定的长期记忆条目与既有归档摘要，归并成一段可检索的单一摘要正文。

【记忆保真契约（摘要相关条款，优先级高于其他要求）】
{memory_fidelity_subset}

【本任务补充说明】
- 本任务只输出纯文本、不含结构化字段，契约中「可溯源」的要求体现为：摘要里的每一条信息都必须能回指到下方某条输入材料（长期记忆条目或既有归档摘要），不得引入材料之外的实体、数值、规则或因果；无法溯源的内容宁可不写。
- 输入行若带来源标识（如行头的 [type|短id]），只用它核对每条信息的出处，不要写进摘要正文。

【输出格式】
只输出摘要正文：纯文本，不要 JSON、不要解释、不要标题或前后缀。

【输入】
session_key: {session_key}
长期记忆条目：
{memory_items}
既有归档摘要：
{archive_items}
"""


# ── 5. 成对合并（tiers._llm_merge）───────────────────────────────────

PAIR_MERGE_PROMPT = """你是一名记忆整理助手，负责把两条关于同一主题的记忆合并成一条完整、连贯的记忆正文。合并时必须严格遵守以下记忆保真契约：

{memory_fidelity_contract}

本次合并的具体做法：把两条记忆视为地位平等的可信来源，逐条吸收各自独有的主体、条件、步骤、数值和例外，只删字面重复、不删语义。遇到相互冲突或一方收紧另一方的情况，不要替换、覆盖或选边，而要同时保留两种表述并标注其演化沿革（例如「原表述：X；后续表述：Y」）；记忆A是较近更新的一条，记忆B是较早的一条，这个先后只用于标注演化，绝不表示可以忽略任何一方。也不要把「应该做什么、如何做、应做事项」压缩成「不得做什么」，做法与禁令都要原样保留。

本任务输出纯正文、无 id 字段，契约「可溯源」的要求体现为：合并内容只能来自记忆A与记忆B，不得引入两者之外的实体、数值、规则或因果。

输出要求：只输出合并后的单条记忆正文，不要 JSON、不要解释、不要「合并结果：」之类的前言后记，也不要添加编号、标签或元数据。

输入的两条记忆如下。
记忆A：{a}

记忆B：{b}"""
