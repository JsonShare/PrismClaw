# pi（pi-mono）上下文窗口控制机制调研

> 调研对象：`/Users/json/Downloads/pi-main 2`（pi-mono monorepo，`@earendil-works/*`，2026-08 快照）
> 与前面四家不同：**这是未压缩的 TypeScript 源码**，不需要拆 asar，行号有效、可 grep、可跑测试。
> 约束：只写能复现的证据，每条给 `文件:行号`；判断与事实分开写（§2–§10 是事实，§11 是缺陷判断，§12 是对我们 v4 的影响）。
> 包体规模：`packages/coding-agent/src` 约 6.1 万行（`find src -name '*.ts' | xargs wc -l`），其中压缩相关 5 个文件约 2.9 千行。

---

## 0. 一句话结论

**pi 的做法是「用一个真实数字当锚，其余全推算」：阈值不是百分比，而是 `window − reserveTokens`；上下文用量不是估出来的，而是拿上一次 provider 返回的 `usage` 当锚，只估算锚点之后新增的消息。**

它暴露 **5 个键**（`compaction.enabled/reserveTokens/keepRecentTokens` + `branchSummary.reserveTokens/skipPrompt`），全是**绝对 token 数**，没有一个百分比，也没有档位。

它和我们 v4 的分歧集中在两处：

| | 我们 v4 | pi |
|---|---|---|
| 触发阈值 | `compact_trigger × h`（比例，随档位变） | `window − reserveTokens`（减法，绝对） |
| 用量来源 | `count_text` 现算（token） | **provider 上报的 `usage.totalTokens`** 当锚 + 尾部估算 |
| 压缩产物 | `<conversation_history_summary>` 消息对（借 WorkBuddy） | **session 日志条目 + `firstKeptEntryId` 指针**（不回写消息） |
| 续接 | 显式续接语 "Please continue…" | 声明式前缀 "The conversation history before this point was compacted into the following summary:" |
| 缓存断点 | 稳定段固定 1–2 个 | **滚动断点**：system + 最后一个工具定义 + 最后一条 user 消息的最后一个 block |
| 壳的组成 | 14 项事实（含目录树、catalogs、reference_sources） | **不含目录树**：工具列表 + 指南 + skills + 项目约定文件 + cwd，无时间戳、无 git 状态 |

其中最后一条最值得注意：**pi 的壳里没有任何"易变事实"，因为易变事实被做成了工具调用**（模型自己 `ls`）。这不是省 token 的技巧，是让"壳永不变化"成立的前提。

---

## 1. 证据地图

```
packages/ai/src/utils/estimate.ts                    用量锚点 + 尾部估算（含"锚点失效"判定）；传 Context 时计入 systemPrompt + tools
packages/ai/src/utils/overflow.ts                    25 条 provider 溢出正则 + 3 种溢出形态 + 3 条排除规则
packages/ai/src/api/simple-options.ts                max_tokens 按剩余上下文钳制（CONTEXT_SAFETY_TOKENS）+ thinking 与答案共享 ceiling
packages/ai/src/api/anthropic-messages.ts:1295-1318  滚动缓存断点（system / 最后工具 / 最后 user 块）
packages/ai/src/types.ts:615                         cacheControlFormat: "anthropic" —— 模型能力字段
packages/ai/scripts/generate-models.ts:1157          context_window || 4096（生成期兜底）
packages/ai/scripts/model-data.ts:169                生成期校验 contextWindow > 0
packages/coding-agent/src/core/compaction/compaction.ts      阈值/cut point/摘要/失败判定
packages/coding-agent/src/core/compaction/utils.ts           摘要序列化时工具结果截 2000 字符
packages/coding-agent/src/core/compaction/branch-summarization.ts  分支摘要的预算与"摘要豁免"
packages/coding-agent/src/core/agent-session.ts:2041-2360    三条自动触发路径 + 一次性恢复护栏
packages/coding-agent/src/core/agent-session.ts:1109,1216-1221  双闸：响应后闸 + 前置闸（skipAbortedCheck=false，禁止续跑）
packages/coding-agent/src/core/session-manager.ts:418-454    压缩条目如何重建上下文
packages/coding-agent/src/core/messages.ts:11-24,176-183     摘要渲染成 user 消息的声明式前缀
packages/coding-agent/src/core/cache-stats.ts                缓存浪费的美元口径
packages/coding-agent/src/core/tools/truncate.ts             工具输出 2000 行 / 50KB
```

---

## 2. 配置面：5 个键，全是绝对数

```ts
// packages/coding-agent/src/core/settings-manager.ts:13-21
export interface CompactionSettings {
	enabled?: boolean;          // default: true
	reserveTokens?: number;     // default: 16384
	keepRecentTokens?: number;  // default: 20000
}
export interface BranchSummarySettings {
	reserveTokens?: number;     // default: 16384 (tokens reserved for prompt + LLM response)
	skipPrompt?: boolean;       // default: false
}
```

读取点：`settings-manager.ts:839/843/846-852/854-858`，默认值在 `compaction.ts:132-136`。

**三个观察**：

1. **没有百分比、没有档位、没有 profile**。想改"什么时候压"，只能改一个绝对 token 数；换窗口时这个数不跟着变（见 §11.1）。
2. **阈值的语义是"减法"**：`shouldCompact` 不引用 `keepRecentTokens`，只引用 `reserveTokens`。
3. `keepRecentTokens` 只影响**切点**（压完保留多少），不影响**何时压**。这两个量在 pi 里是解耦的——和我们 v4 的 `compact_trigger × h` 与 `working_set_ratio × h` 同构，但我们的两个都由 `h` 派生，pi 的是两个独立绝对值。

UI 侧只有开关与两个数字（`settings-selector.ts` 的 compaction 分组），另有 `/compact [instructions]` 命令（`interactive-mode.ts:3065-3066`）。

---

## 3. 窗口事实源：生成期落盘，运行期不查网络

- 模型目录由 `packages/ai/scripts/generate-models.ts` 从 **models.dev** 的 `https://models.dev/api.json` 抓取并生成 TS/JSON（`:1405-1407`）。
- 生成期对缺失字段有兜底：`contextWindow: model.context_window || 4096`、`maxTokens: model.max_tokens || 4096`（`:1157-1158`）。
- 生成期有强校验：`contextWindow` 必须是有限正数，否则 `errors.push`（`scripts/model-data.ts:169-174`），校验不通过不能发包。
- 运行期**没有**任何按需回查（对比我们原方案的 `litellm.get_model_info` 网络回退，这是反面教材）。
- 自定义 provider 的兜底是 **128000**（`coding-agent/src/core/provider-composer.ts:160`、`branch-summarization.ts:312`）。

**方向值得抄**：兜底值取"保守小值（4096）"而不是"乐观大值（131072）"。生成期就拒绝缺窗口的模型，比运行期猜一个 131072 安全一个量级——这正是我们 INV4 的意图，pi 的做法更硬。

---

## 4. 计数：锚点 + 增量，而不是全量估算

这是 pi 最值得学的一段（`packages/ai/src/utils/estimate.ts`）。

```ts
// :21-22
const CHARS_PER_TOKEN = 4;
const ESTIMATED_IMAGE_CHARS = 4800;

// :23-25  原生 totalTokens 优先，否则分量相加
export function calculateContextTokens(usage: Usage): number {
	return usage.totalTokens || usage.input + usage.output + usage.cacheRead + usage.cacheWrite;
}
```

估算函数本身很朴素（字符/4，图片按 4800 字符），但**用法**不朴素：

```ts
// :96-113  getLastAssistantUsageInfo：从后往前找"最近的、可信的" usage
const usageAppliesToPrefix = assistant.timestamp >= latestPrefixTimestamp;
if (usageAppliesToPrefix && assistant.stopReason !== "aborted" && assistant.stopReason !== "error"
    && calculateContextTokens(assistant.usage) > 0) { usageInfo = { usage, index: i }; }
```

三条排除：`aborted`（用户中断，数字不完整）、`error`（没有真实请求）、**usage 全零**（有些代理返回 0）。

```ts
// :115-125  锚点 + 尾部估算
const usageTokens = calculateContextTokens(usageInfo.usage);
let trailingTokens = 0;
for (let i = usageInfo.index + 1; i < messages.length; i++) trailingTokens += estimateMessageTokens(messages[i]);
return { tokens: usageTokens + trailingTokens, ... };
```

**`usageAppliesToPrefix` 是这里唯一的巧妙处**：如果一条 assistant 回复之后又被插入了"更早时间戳"的前缀消息（典型场景：压缩产生的摘要被插到历史前面），那条 usage 描述的就不再是当前前缀，必须弃用。注释原文（`:99-101`）：

> A newer prefix message was inserted after this response (for example, a compaction summary), so its usage cannot describe the current prefix.

工具 schema 的记账也做了增量处理（`:154-172`）：

- 有锚点时：只补算**尾部 toolResult 引入的、新增的**工具（靠消息上的 `addedToolNames`），不重复算整张工具表。
- 无锚点时：`systemPrompt + JSON.stringify(tools)` 全量计入。

> 对比我们 v4：我们用 `count_text` 把壳重算一遍，得到 `s`。pi 的做法是"provider 说多少就是多少，我只算它没看见的部分"。前者更自洽（可离线、可确定性），后者更准（不吃 tokenizer 偏差）且**免费**。两者不冲突：pi 的锚点值恰好可以当作我们 `s` 的交叉校验。

---

## 5. 触发：一个减法 + 三条自动路径

### 5.1 阈值

```ts
// packages/coding-agent/src/core/compaction/compaction.ts:235-238
export function shouldCompact(contextTokens, contextWindow, settings): boolean {
	if (!settings.enabled) return false;
	return contextTokens > contextWindow - settings.reserveTokens;   // 严格大于
}
```

`reserveTokens` 的语义在 `settings-manager.ts:20` 直接写明：**"tokens reserved for prompt + LLM response"**——它同时承担"给输出留空间"和"给下一次请求的系统提示留空间"。这一条与我们 v4 的 `r = reserve` 一致，但 pi 把它同时当作**触发阈值的一部分**，所以 `reserve` 越大，压缩越早。我们 v4 里 `r` 只进几何、阈值另由 `compact_trigger × h` 决定——两种都自洽，但 pi 少一个概念。

### 5.2 三条自动路径（`agent-session.ts:2041-2152`）

方法注释本身就写清了分类（`:2032-2046`）：

| 路径 | 触发条件 | 是否重试被中断的那一轮 |
|---|---|---|
| 1. overflow 有重试 | 上下文溢出错误，或"可恢复的 length 截断" | 是，压缩后 `agent.continue()` 重试**一次** |
| 2. overflow 无重试 | 响应**成功**但已超窗（provider 静默接受溢出） | 否（成功响应无法 continue） |
| 3. threshold | 有效用量或估算用量越过阈值 | 否 |

配套护栏（每条都对应一个真实踩过的坑，测试逐条覆盖）：

- **`_overflowRecoveryAttempted`**（`:334`，置位 `:2114`，重置 `:625/:677`）：整轮只允许一次"压缩+重试"，第二次仍截断就报错收尾（测试：`suite/agent-session-compaction.test.ts:408`）。
- **sameModel 判定**（`:2064-2070`）：从 8K 模型切到 128K 模型后，**旧模型产生的溢出错误不能再触发新模型的压缩**。
- **stale 判定**（`:2072-2078`）：时间戳早于最近一次压缩条目的 assistant 消息，其 usage/错误一律不采信，否则"压完第一轮又立刻压一次"。
- **错误消息也走阈值判定**（`:2117-2146`）：`stopReason === "error"` 或 usage 全零时，退化为 `estimateContextTokens(messages)`，避免"一直 529 的会话永远不会压缩、上下文记账从此失效"。

### 5.2b 双闸：检查点不止"响应后"，还有"发送前"

上面的三条路径都从 `_checkCompaction()` 进入，而它有两个调用点，构成**两道闸**：

| 闸 | 调用点 | 参数 | 为什么需要它 |
|---|---|---|---|
| 响应后闸 | `_handlePostAgentRun()` → `:1109` | `skipAbortedCheck = true` | 每轮结束后按最新 usage 判定 |
| **发送前闸** | `prompt()` → `:1216-1221` | `skipAbortedCheck = **false**` | 上一轮被用户中断（`aborted`）时 usage 不完整、响应后闸被跳过，只有前置闸能兜住 |

代码注释写明了动机（`:1216-1217`）：

> Check if we need to compact before sending (catches aborted responses). The user's new prompt is sent below, so do not call `agent.continue()` here.

**要点**：前置闸显式传 `skipAbortedCheck = false`，让 `aborted` 消息也参与判定；同时它**不**调用 `agent.continue()`（因为马上要发新 prompt，续跑会重复）。这是一对必须成对出现的约束——只加闸不改 skip 位等于没加，加了 skip 位却忘了禁 continue 就会多发一轮。

> 对照我们 v4：设计稿只写了"响应后判定"，没有任何前置闸。**用户按 Esc 中断是所有 agent 产品最高频的操作之一，而它恰好制造了 usage 不可用的状态**——这是 v4 的一个实质缺口。

### 5.3 溢出检测：25 条正则 + 3 种形态 + 3 条排除

`packages/ai/src/utils/overflow.ts:37-63` 列了 25 条 provider 错误模式（Anthropic/OpenAI/Google/xAI/Groq/OpenRouter/Together/llama.cpp/LM Studio/Copilot/MiniMax/Kimi/DS4/Cerebras/Mistral/z.ai/DashScope/Ollama…），`:74-78` 又列了 **3 条排除**——因为 Bedrock 的限流错误文案是 `"Too many tokens, please wait before trying again."`，会误命中 `/too many tokens/i`：

```ts
const NON_OVERFLOW_PATTERNS = [
	/^(Throttling error|Service unavailable):/i,   // Bedrock 非溢出
	/rate limit/i,
	/too many requests/i,
];
```

三种溢出形态（`:134-163`）：

1. **报错型**：`stopReason === "error"` 且错误文案命中模式（且不命中排除）。
2. **静默型**（z.ai）：`stopReason === "stop"` 但 `input + cacheRead > contextWindow`。
3. **填满型**（小米 MiMo）：`stopReason === "length"` 且 `output === 0` 且 `input + cacheRead ≥ 0.99 × contextWindow`——服务端把输入截到刚好填满，一点输出空间都不剩。

> 这一节对我们价值最大：我们 D14/D21 只说"截断要可见"，pi 给出了**"怎么在 20 个 provider 上可靠地知道它发生了"**的具体形状，而且明确了"哪些错误看起来像溢出但不是"。

### 5.4 length 截断的"可恢复"判定：用钳制前的目标值

```ts
// overflow.ts:171-173
export function isRecoverableLength(message, desiredMaxOutput): boolean {
	return message.stopReason === "length" && desiredMaxOutput > 0 && message.usage.output < desiredMaxOutput;
}
```

调用点传的是 **`this.model.maxTokens`（钳制前的原始上限）**，`agent-session.ts:2083`：

> A length stop is recoverable when output ended below the model's original desired limit, **independent of the configured context size or any context-clamped provider request limit**.

这正是我们 D14「`max_tokens` 被夹到 0 后三条信号同时失效」的解：**不要拿钳制后的值当基准，要拿钳制前的目标值当基准**。pi 因为 `clampMaxTokensToContext` 会把 `max_tokens` 压到剩余空间（`simple-options.ts:15-19`），如果拿钳制后的值比较，就会永远得出"模型自己停了"的错误结论。

---

## 6. 压缩实现：切点、摘要、失败判定

### 6.1 切点算法（`compaction.ts:403-461`）

从最新往回累加 `estimateTokens`，累到 `keepRecentTokens` 就停，然后在**合法切点**上取整：

- 合法切点 = user / assistant / bashExecution / custom / branchSummary / compactionSummary，**toolResult 永远不是切点**（`:308-321`），否则工具结果会和它的 toolCall 分离。
- 切在 assistant 上时，其后的 toolResult 自然被保留。
- 若切点落在**一轮对话中间**，额外算出 `turnStartIndex`，走 §6.3 的 split-turn 双摘要。

### 6.2 摘要 prompt：结构化 markdown，而非自由文本

`compaction.ts:467-498` 的 `SUMMARIZATION_PROMPT` 强制九段式：

```
## Goal / ## Constraints & Preferences / ## Progress(Done/In Progress/Blocked)
## Key Decisions / ## Next Steps / ## Critical Context
```

并附一条硬要求：`Preserve exact file paths, function names, and error messages.`（`:498`）

系统提示另有一句防跑偏（`utils.ts:154-158`）：

> Do NOT continue the conversation. Do NOT respond to any questions in the conversation. ONLY output the structured summary.

会话内容不是原样喂进去的，而是**序列化成文本**再包 `<conversation>`（`compaction.ts:686-694`）：

```
<conversation>
[User]: ...
[Assistant tool calls]: read(path="src/x.ts")
[Tool result]: ...（每条截到 2000 字符）
</conversation>

<previous-summary>...</previous-summary>   ← 仅迭代压缩时
```

两个副作用，都是设计意图：**模型不会把历史当成"待续写的对话"**；工具结果被压到 2000 字符（`utils.ts:87` 的 `TOOL_RESULT_MAX_CHARS`），带 `[... N more characters truncated]` 标记。

### 6.3 迭代压缩：不是重写，是"更新"

第二次压缩时，`previousSummary` 存在 → 改用 `UPDATE_SUMMARIZATION_PROMPT`（`compaction.ts:500-539`），规则原文：

> PRESERVE all existing information… ADD new progress… UPDATE Progress（In Progress → Done）… PRESERVE exact file paths, function names, and error messages

也就是说，**摘要是有状态的**：每次压缩都在更新同一份"上下文检查点"，而不是对历史重新摘要。测试 `compaction.test.ts:482` 专门验证这一点：`previousSummary` 必须是 "First summary"，且被摘要的文本里**不能**再包含上一份摘要（`expect(summarizedText).not.toContain("First summary")`）。

### 6.4 split turn：两次调用，两个预算

切点落在轮中时（`compaction.ts:888-927`）：

| 调用 | 内容 | `max_tokens` |
|---|---|---|
| 历史摘要 | `messagesToSummarize` | `floor(0.8 × reserveTokens)`，且不超过 `model.maxTokens`（`:673-676`） |
| 轮前缀摘要 | `turnPrefixMessages` | `floor(0.5 × reserveTokens)`（`:984-987`，注释 "Smaller budget for turn prefix"） |

两次结果用 `\n\n---\n\n**Turn Context (split turn):**\n\n` 拼起来（`:926`），usage 相加（`combineUsage`，`:99-120`）。

### 6.5 失败判定：`length` 的摘要不许落盘

```ts
// compaction.ts:545-553
if (response.stopReason === "error")  return `${label} failed: ...`;
if (response.stopReason === "length") return `${label} failed: generation hit the token cap and the summary is incomplete`;
```

注释（`:541-544`）：

> A length stop contains partial text and **must not become a session checkpoint**.

另外两条也硬性拒绝：摘要里出现 `toolCall`（`:720-722`）、`firstKeptEntryId` 缺失（`:954-956`，提示"session may need migration"）。

### 6.6 文件清单跨压缩传递

每次压缩都把 `readFiles` / `modifiedFiles` 从**上一份压缩条目**的 `details` 里继承，再叠加本段消息里的工具调用（`compaction.ts:42-70`），最后以 XML 追加到摘要末尾（`utils.ts:67-78`）：

```xml
<read-files>
src/a.ts
</read-files>
<modified-files>
src/b.ts
</modified-files>
```

**这是"压缩后模型不知道改过哪些文件"的工程解**：不靠模型记忆，靠结构化清单 + 逐代继承。分支摘要里同样做（`branch-summarization.ts:200-216`），并且明确只从 pi 自己生成的摘要继承（`!entry.fromHook`），避免把扩展写的摘要当事实来源。

### 6.7 摘要请求本身不写缓存

```ts
// compaction.ts:587-594
const requestOptions: SimpleStreamOptions = {
	...options,
	cacheRetention: "none",              // 一次性摘要，不值得写缓存
	sessionId: options.sessionId ?? uuidv7(),
	toolChoice: "none",
};
```

`cacheRetention: "none"` 会一路传到 provider 层（`ai/src/api/openai-responses.ts:133-134` 直接丢弃 sessionId；`anthropic-messages.ts:50-72` 决定是否发 `cache_control`）。**"一次性请求不要污染缓存"是一条容易被忽略的成本规则**——写缓存本身是计费的（cacheWrite ≫ cacheRead）。

---

## 7. 产物形状：session 条目 + 指针，不回写消息

这是与 WorkBuddy 最大的结构差异。

```ts
// session-manager.ts:69-80
export interface CompactionEntry extends SessionEntryBase {
	type: "compaction";
	summary: string;
	firstKeptEntryId: string;
	tokensBefore: number;
	details?: T;          // readFiles / modifiedFiles
	usage?: Usage;        // 生成这份摘要花了多少
	fromHook?: boolean;
}
```

重建上下文（`session-manager.ts:418-454`）：

1. 沿会话树取路径；
2. 找路径上**最后一个** `compaction` 条目；
3. 上下文 = `[compaction 条目]` + `firstKeptEntryId` 起、到该 compaction 之前的条目 + 该 compaction 之后的全部条目。

三个直接后果：

- **历史是 append-only 的，永不改写**。压缩只是"加一条指针 + 从现在起换一个读取起点"。
- **多次压缩天然不嵌套**：只认最后一个（测试 `compaction.test.ts:412` "only latest matters"）。
- **可逆/可回溯**：切分支时旧历史仍在日志里，这正是它支持"会话树导航 + 分支摘要"的前提（`branch-summarization.ts` 整个文件的动机）。

渲染给模型时是一条 **`role: "compactionSummary"` 的虚拟消息**，`convertToLlm` 把它变成 `user` 消息（`messages.ts:176-183`），正文是声明式前缀（`messages.ts:11-17`）：

```
The conversation history before this point was compacted into the following summary:

<summary>
...
</summary>
```

> 与 WorkBuddy 的对照：WorkBuddy 伪造一对 `user: "/compact"` + `assistant: "<conversation_history_summary>…"` 消息；pi 用日志指针 + 一条虚拟消息。**WorkBuddy 需要下游按正则识别"这是压缩产物"，pi 不需要——类型系统里就有 `compactionSummary`。** 我们 v4 采纳的是 WorkBuddy 形状，理由"可被历史正则识别"在 pi 这里被绕过了：**如果我方消息模型能加类型，pi 的方案更干净**。

---

## 8. 段级上限：三处，全是常量

| 位置 | 上限 | 超限处置 | 证据 |
|---|---|---|---|
| 工具输出（bash/read/grep） | **2000 行 / 50KB**，先到先算 | 截断并**落盘全文**，回填 `[Showing lines a-b of N. Full output: /tmp/...]` | `tools/truncate.ts:11-12`；`bash.ts:430-440` |
| grep 单行 | **500 字符** | 截断 | `truncate.ts:13` |
| 摘要序列化中的单条工具结果 | **2000 字符** | `[... N more characters truncated]` | `compaction/utils.ts:87-100` |
| 图片（估算用） | **4800 字符/张** | 折算 token | `compaction.ts:244`、`estimate.ts:22` |

与 WorkBuddy 的区别值得记一笔：**WorkBuddy 对工具结果做"剥骨架"（超 256KB 就只剩结构 + `_meta.compacted`），pi 对它做"截断 + 落盘换引用"**（全文在 `/tmp`，模型需要时可以再 `read`）。pi 的做法对"模型确实需要那 5000 行"的场景更友好，代价是留下磁盘文件与二次读取的轮次。

---

## 9. 缓存：滚动断点 + 模型能力字段 + 美元口径

### 9.1 断点位置：滚动，不是固定前缀

`ai/src/api/anthropic-messages.ts` 三处：

- system prompt 整块（`:1015/:1022/:1031`，OAuth 时身份行 + 真提示各一个）；
- **最后一个工具定义**（`:1360`：`...(cacheControl && index === tools.length - 1 ? { cache_control: cacheControl } : {})`）；
- **最后一条 user 消息的最后一个 block**（`:1295-1318`，注释 "Add cache_control to the last user message to cache conversation history"）。

这是"尾部滚动断点"（Claude Code 同款）：每轮把断点推到当前对话前沿，于是**整段历史都被增量缓存**。前提是历史不变——pi 靠 append-only 保证。

我们 v4 是"稳定段固定断点"，出发点不同（我们担心的是壳重建毁前缀）。两种不冲突，但 pi 的做法说明：**如果历史本身 append-only，尾部断点比前缀断点更省**。

### 9.2 缓存能力是模型字段（D19 被独立实现证实）

```ts
// ai/src/types.ts:615
/** Cache control convention for prompt caching. "anthropic" applies Anthropic-style `cache_control`
 *  markers to the system prompt, last tool definition, and last user, assistant, or tool-result text content. */
cacheControlFormat?: "anthropic";
```

同组还有 `supportsCacheControlOnTools`（`:668-670`，某些 provider 不接受工具上的 cache_control）、`supportsLongCacheRetention`（`:623-624`，`prompt_cache_retention: "24h"` / `cache_control.ttl: "1h"`）、`sendSessionAffinityHeaders`。

> 我们 v4 §4.5 把 `cache_control_format` 当"新增设计"，并在调研里只引了 WorkBuddy 的 `cacheControlFormat: "anthropic"`。**pi 是第二个独立实现，且粒度更细**（工具上能不能发、能不能 1h、要不要 session 亲和头）。这条可以升格为"行业事实"而不是"某家的做法"。

### 9.3 缓存浪费按美元计，且压缩是"合法的基线重置"

`cache-stats.ts`：

```ts
// :6   Anthropic 默认 TTL 5 分钟；超过这个空闲时间就当"大概是过期了"
export const CACHE_TTL_MS = 5 * 60 * 1000;
// :9  单轮 miss ≤ 1024 token 视为断点粒度噪声，不计
const NOISE_FLOOR_TOKENS = 1024;
```

统计口径（`:107-119`）：遇到 `compaction` / `branch_summary` 条目时 **`prev = undefined`**，注释原文：

> The context legitimately changed; the next turn's prompt is new content, not re-billed content. **Model switches are NOT exempt**: they re-bill the full prompt and should be counted.

即：压缩导致的前缀失效**不算浪费**（是设计内事件），但换模型导致的重算**算浪费**。这个区分比我们 v4 的"降级/配置变更写进变更说明"更精确——它把"哪一种失效应该被追责"编码进了指标。

每条 miss 还带 `idleMs`、`modelChanged`、`missedCost`（`:19-30`），TUI 里直接提示"这次 miss 多花了多少钱"。

---

## 10. 可观测性与状态

| 机制 | 内容 | 证据 |
|---|---|---|
| 事件 | `compaction_start {reason: manual\|overflow\|threshold}` / `compaction_end {reason, result, aborted, willRetry, errorMessage}` / `session_compact` / `session_compact_failed` | `extensions/types.ts:595-628`；`agent-session.ts:2178/2286/2325` |
| 状态查询 | `isCompacting`（自动/手动/分支摘要三个 controller 任一存在即为真） | `agent-session.ts:958-964` |
| 用量展示 | `getContextUsage()` → `{tokens, contextWindow, percent}` | `agent-session.ts:3298-3345` |
| **诚实未知** | 压缩后若还没有"压缩之后的 assistant usage"，返回 **`{tokens: null, percent: null}`** | `agent-session.ts:3311-3332` |
| 压缩次数 | 不存计数器，**从日志里数** `entries.filter(type==='compaction').length` | `interactive-mode.ts:3851-3853` |
| 取消 | `abortCompaction()` 中止 controller；手动压缩前先 `await this.abort()` 停掉当前流 | `agent-session.ts:1864-1866/2019` |

`getContextUsage` 的"不知道就说不知道"很值得一提（`:3306-3310` 注释）：

> After compaction, the last assistant usage reflects pre-compaction context size. We can only trust usage from an assistant that responded after the latest compaction. If no such assistant exists, **context token count is unknown until the next LLM response.**

这正是我们 D14 那类"数字在撒谎"的反面：**宁可为 null，也不给一个基于旧锚点的假百分比**。

---

## 11. 缺陷与风险（我的判断，附证据）

### 11.1 默认值与窗口没有不变式：32K 窗口下"压完即超窗" ★

默认 `reserveTokens = 16384`、`keepRecentTokens = 20000`（`settings-manager.ts:15-16`）。二者相加 **36384**。

- 窗口 131072：`36384 < 131072`，正常。
- 窗口 **32768**：保留 20000 + 预留 16384 = 36384 > 32768 → **压缩刚做完，下一次请求就已经超过窗口**。
- 而且阈值是 `32768 − 16384 = 16384`，小于 `keepRecentTokens = 20000`，于是**压缩完立刻仍处"超阈值"状态**。

代码里**没有任何校验**要求 `keepRecentTokens + reserveTokens < contextWindow`——grep `keepRecentTokens` 全部命中只有 settings 定义与读取（`settings-manager.ts:16/843/850`）和 compaction 内部使用，没有 validator。

更微妙的是它的后果不是报错，而是**静默空转**：`prepareCompaction` 在"没有可摘要的消息"时返回 `undefined`（`compaction.ts:806-808`），而测试 `compaction.test.ts:465`（"should skip repeated compactions when kept messages still fit"）明确把这个行为固化下来。所以小窗口模型的表现是：**每轮都判定"该压了"、每轮都压不动、直到真正溢出**。

> 对照我们 v4 §3.1：`keep_recent = 0.0916 × h` 且 `h = w − r − s − d − tools`，天然满足 `keep_recent < h < w − r`。**这不是巧合，是把"保留量"写成余量的比例而不是绝对值的直接收益。** pi 这里正是"两个独立绝对值之间缺一条等式"的教科书案例。

### 11.2 压缩逻辑有两份实现

- `packages/coding-agent/src/core/compaction/compaction.ts` — **1013 行**，抛 `Error`，返回 `CompactionResult`。
- `packages/agent/src/harness/compaction/compaction.ts` — **848 行**，返回 `Result<T>` + `CompactionError`（`agent/src/harness/types.ts`）。

两者都实现了 cut point、摘要、文件清单、`cacheRetention: "none"`。行数差 165 行、错误模型不同（throw vs Result），是典型的重构中间态。**风险**：修一处漏一处，且摘要 prompt 会漂移（这正是我们 D9 那类"example 与 live 漂移"的同类问题，只是这里漂的是代码）。

### 11.3 没有压缩次数上限，靠"结构上压不动"兜底

没有 WorkBuddy 的 `limit-reached`，也没有 `max_compactions`。防无限循环靠两件事：`prepareCompaction` 无可摘要内容即 `undefined`，以及 `_overflowRecoveryAttempted` 只放行一次"压缩+重试"。

**我的判断：这个替代方案在 11.1 的前提下是脆弱的**——如果 `keepRecentTokens` 被调到极小（测试里就出现过 `keepRecentTokens: 1`），每次压缩只砍掉一点点，压缩次数就由"每轮增长多少"决定，理论上可无限次。没有计数上限意味着**成本失控没有硬闸**。

### 11.4 字符/token 比固定 4，对中文与代码偏差大

`CHARS_PER_TOKEN = 4`（`estimate.ts:21`）、`compaction.ts:263-265` 自述 "This is conservative (overestimates tokens)"。

- 英文散文：约 4 字符/token，准确。
- 中文：约 1.5–2 字符/token → **低估**。
- 代码/JSON：约 3 字符/token → 略低估。

而 `compaction.ts:665-676` 用 `reserveTokens` 反推摘要的 `max_tokens`、`simple-options.ts:17` 用估算值反推可用输出空间——**估算偏差会直接变成"请求被拒"或"输出被夹"**。中文会话下这套估算偏乐观，恰好是最危险的方向。

（这一点我们 v4 同样存在：`chars_per_token = 4` 单点换算。区别是我们用它算 cap，不用它算"还能不能再发一次请求"。）

### 11.5 工具结果"截断 + 落盘"，磁盘会积

`bash.ts:430-440` 把全文写到临时文件并在正文里回填路径。会话越长、命令输出越大，临时文件越多，而清理策略不在本次调研范围内（未找到 TTL/清理代码，属"未证实"）。

### 11.6 两个同名 `estimateContextTokens`，口径不一致 ★★

这是 §11.2「两份实现」的**更严重版本**——不是两个模块各有一份，而是**同一个函数名、两种语义，被不同调用点混用**：

| 实现 | 签名 | 是否计入 `systemPrompt + tools` |
|---|---|---|
| `packages/ai/src/utils/estimate.ts:114-142` | `(context: Context \| Message[])` | **会**：无锚点时 `prefixTokens = estimateTextTokens(systemPrompt) + estimateToolsTokens(tools)`（`:134-141`） |
| `packages/coding-agent/src/core/compaction/compaction.ts:202-230` | `(messages: AgentMessage[])` | **不会**：只遍历 messages，完全不认识系统提示与工具表 |

混用点：

- `simple-options.ts:17`（算可用输出空间）传 `Context` → 走**带壳**的版本；
- `agent-session.ts:2130`（零 usage / 报错时的阈值回退路径）传 `messages` → 走**不带壳**的版本；
- `agent-session.ts:294` 的 `estimateMessagesTokens`（算压缩后 `estimatedTokensAfter` 并上报）同样**不带壳**。

后果有两个，方向相反：

1. **阈值回退路径系统性低估**。这条路径专门为「provider 一直报错 / 返回全零 usage」的会话兜底（对应 8328），而在这种会话里恰恰**没有真实 usage 可用于隐式补上壳**。壳越大（AGENTS.md 越长、skills 越多），低估越严重——而 pi 的壳正是无上限的（见 §8）。
2. **压缩前后两个数字不同源，收益被高估**。`tokensBefore` 取 `estimateContextTokens(buildSessionContext(pathEntries).messages).tokens`（`compaction.ts:777`，不带壳），`estimatedTokensAfter` 取 `estimateMessagesTokens`（不带壳）——这一对自洽；但**当 usage 可用时** `contextTokens` 取的是 provider 的真实值（含壳），于是「压前 80k → 压后 30k」里的 80k 含壳、30k 不含壳，**省下的量被多算了一个壳**。

> 这正是我们 D22 的同构病：**两处各自看起来对，拼起来不闭合**。差别是 v4 的 D22 是"cap 只改 s 不改壳"导致的恒等式空转，pi 这里是"同名函数两个口径"导致的记账错位。共同教训：**任何参与恒等式的量，必须只有一个来源**。v4 的单一 `s_budget` 在这一点上比 pi 干净，这也是不该为了"更准"而引入第二套计数的理由。

### 11.7 还有一层隐含 reserve：`CONTEXT_SAFETY_TOKENS`

`simple-options.ts:12` 定义了 `CONTEXT_SAFETY_TOKENS = 4096`，在 `clampMaxTokensToContext` 里参与钳制：

```ts
const available = model.contextWindow - estimateContextTokens(context).tokens - CONTEXT_SAFETY_TOKENS;
return Math.min(maxTokens, Math.max(MIN_MAX_TOKENS, available));   // 下限 1
```

于是输出空间被**两道 reserve 依次削**：配置层的 `reserveTokens = 16384`（决定"何时压"），请求层的 `4096`（决定"这次能出多少"）。再加上 thinking 预算与答案共享同一个 ceiling（`MIN_ANSWER_TOKENS = 1024`，`:55`/`:74-77`），**推理档位开得高时，真正的答案空间可能只剩 1024 token**。

`Math.max(MIN_MAX_TOKENS, ...)` 的下限是 **1**——上下文极满时 `max_tokens` 会被压到 1，而不是拒绝请求。这就是我们 D14「`max_tokens` 被夹到 0 后三条信号同时失效」的实测来源，只不过 pi 的下限是 1 而非 0，症状相同：**响应必定 `length` 截断，且看起来像"模型自己停了"**。

---

## 12. 对我们 v4 的影响

### 12.1 被证实（可以升格为行业事实）

| 我们的结论 | pi 的独立证据 |
|---|---|
| D19：缓存能力应是模型能力字段 | `types.ts:615 cacheControlFormat`，且更细（工具上可否、1h、session 亲和） |
| INV8：截断必须可见 | 三处截断全部带结构化标记与"省略了多少" |
| 压缩产物要有固定外壳 | pi 用类型化 `compactionSummary` + `<summary>` 包裹（更强） |
| D21 类：不许把部分产物当成品 | `stopReason === "length"` 的摘要**拒绝落盘**（`compaction.ts:549-551`） |
| 段级 cap 是常量 | 2000 行 / 50KB / 2000 字符 / 4800 字符，全硬编码，零配置 |

### 12.2 需要我们改的（五条，按重要性）

**① `s` 的计算：加一个 provider 锚点做交叉校验（改 §3.1/§3.3）**

v4 用 `count_text` 算 `s`，自洽但会系统性偏差。pi 的做法（`usage.totalTokens` 锚 + 尾部估算）给出了一个**免费的校准源**：每次响应后都有真实用量，可以拿它反推"我们的 `count_text` 偏高/偏低了几个百分点"，并把这个比值记进指标。不必改变 v4 的决策链，只需增加一条 `budget.estimate_drift{model}` 指标。

**② 续接语可以退化为"声明式"（改 §5.3）**

我们照抄了 WorkBuddy 的 "Please continue with the conversation based on the summarized context above."。pi 不用指令，用陈述："The conversation history before this point was compacted into the following summary:"。**陈述式不假设"必须继续"，在用户刚刚中断/切换话题时更安全**；指令式在"压缩后自动续跑"的场景更有效。结论：**保留指令式，但把它和"是否 willRetry"绑定**——只有自动续跑时加指令，手动 `/compact` 时只给陈述式前缀。

**③ 加一条配置不变式（新增 §6 校验项）**

pi 的 11.1 缺陷直接证明我们 v4 需要显式写下：`keep_recent + reserve < w` 必须成立，否则压缩完即超窗。我们当前靠"余量比例"隐式满足，但**没有断言**。P2 验收里应加一条：`assert(keep_recent + reserve + s + d + tools <= w)`，对 8192/16384/32768 三档都要过。

**④ 补一道前置闸（改 §5.2，本轮新增）**

见 §5.2b。v4 只在"响应后"判定压缩，而 `aborted` 消息的 usage 不可用恰是最高频场景。需要成对增加：前置闸 + 对 `aborted` 不跳过 + **前置闸内禁止续跑**。

**⑤ 任何进恒等式的量只允许一个来源（改 §3.1，本轮新增）**

见 §11.6。pi 的 `estimateContextTokens` 同名两义、带壳不带壳混用，导致阈值回退路径低估、压缩收益高估。v4 的单一 `s_budget` 在这一点上更干净，**不要为了"更准"再引入第二套计数**；provider 锚点只做 `budget.estimate_drift` 指标，不进决策链。

### 12.3 不建议采纳的

- **绝对 token 配置（5 个键）**：pi 的 11.1 正是绝对值方案的必然产物——换窗口时数字不跟着变，且没有校验。我们 v4 的"比例 + 余量"更抗漂移，**不要退回去**。
- **不设压缩次数上限**：`limit-reached` 是我们比 pi 和 WorkBuddy 都更该保留的概念（WorkBuddy 有状态、pi 没有）。
- **摘要不重试上限**：pi 用 `retryAssistantCall` + 全局 retry 策略（`settings.retry.maxRetries = 3`），没有针对"摘要"的独立预算。我们 v4 §5.5 写"重试 ≤ 2"更明确，保留。

### 12.4 一个可以直接抄的工程细节

**文件清单跨压缩继承**（§6.6）：`<read-files>` / `<modified-files>` XML 逐代继承，且只从自己生成的摘要继承（`!fromHook`）。我们 v4 完全没写这一块——压缩后模型最容易丢的就是"我改过哪些文件"。建议加进 §5.3 的产物形状。

---

## 13. 复现命令

```bash
cd "/Users/json/Downloads/pi-main 2"

# 配置面（5 个键）
grep -n "reserveTokens\|keepRecentTokens" packages/coding-agent/src/core/settings-manager.ts

# 阈值（减法，不是百分比）
sed -n '235,238p' packages/coding-agent/src/core/compaction/compaction.ts

# 用量锚点 + 尾部估算
sed -n '96,130p' packages/ai/src/utils/estimate.ts

# 25 条溢出正则 + 3 条排除
sed -n '37,80p' packages/ai/src/utils/overflow.ts

# 滚动的缓存断点
sed -n '1293,1320p' packages/ai/src/api/anthropic-messages.ts

# 双闸：前置闸（skipAbortedCheck=false）+ 响应后闸
sed -n '1105,1115p;1214,1224p' packages/coding-agent/src/core/agent-session.ts

# 两个同名 estimateContextTokens 的口径差异（带壳 vs 不带壳）
sed -n '114,143p' packages/ai/src/utils/estimate.ts
sed -n '202,231p' packages/coding-agent/src/core/compaction/compaction.ts

# 第二层 reserve：CONTEXT_SAFETY_TOKENS / MIN_ANSWER_TOKENS
sed -n '12,19p;54,56p;74,77p' packages/ai/src/api/simple-options.ts

# 压缩条目如何重建上下文（只认最后一个 compaction）
sed -n '418,454p' packages/coding-agent/src/core/session-manager.ts

# 跑压缩相关测试（faux provider，不花钱、不联网）
npx vitest run packages/coding-agent/test/compaction.test.ts
npx vitest run packages/coding-agent/test/suite/agent-session-compaction.test.ts
```

---

## 14. 未证实的部分（诚实清单）

1. **`models.dev` 的 `context_window` 是输入窗口还是总窗口**。生成期只做 `> 0` 校验，没有"是否含输出"的语义校验。若某 provider 报的是总窗口，pi 会在该 provider 上系统性高估可用输入。
2. **临时文件（截断全文）的清理策略**。`bash.ts` 只写不删，本次未找到 TTL 或配额代码。
3. **`packages/agent/src/harness/compaction` 与 `coding-agent` 那份谁是"新"**。从 `Result<T>` 错误模型看 harness 更像新实现，但没有 git 历史（快照无 `.git`），无法确证。
4. **压缩期间的 UI 表现**。`isCompacting` 存在、`compaction_start/end` 事件存在，但 TUI 具体如何呈现 20–40 秒的等待未在本次阅读范围内确证。
5. **provider 侧是否对"压缩请求"有特殊计费**。pi 只是把 `cacheRetention` 设为 `"none"`，没有专门的标签字段（对比我们 v4 §5.4 的 `purpose="compaction"`）。
