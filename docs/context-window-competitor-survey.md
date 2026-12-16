# 竞品上下文窗口控制机制调研（第二版）

> 调研对象：WorkBuddy / GenFlowPro / 智合AI / 妙手（catpaw-moon）
> 约束：**只写能复现的证据**。查不到的一律写「未在分发包内找到」，不推测。
> 行号说明：Electron 主 bundle 是**单行压缩**的，行号无意义。对这类文件给出「检索标识符 + 上下文原文」，命令附在 §7，可原样复跑。智合AI 是未压缩源码，行号有效。

---

## 0. 对第一版的更正

第一版的结论是「**四家没有一个在客户端做窗口几何**」，依据是「客户端没有 token 计数器」。**这个结论错了，而且错在方法上**——"没有 token 计数器"只能证明没有按 token 算，不能证明没有做预算。

重查后的事实：

**WorkBuddy 在客户端做了大量预算控制。** 它不用 token，用**字符**；不做全局等式，做**段级上限**。第一版漏掉它，是因为我只打开了 `cli/dist/codebuddy-lite-wb.mjs` 和 `main/node.js`，而真正的 prompt 构建代码在 `@genie/agent-harness/cli/dist-server/*.cjs`（31 MB / 67 个模块）。我第一次扫这个目录用的关键词是 `preMessageCompactPct`，它只命中 5 处配置管道，于是我以为那里没东西——**这是找错关键词就当成了不存在。**

同时明确一条经得起验证的结论：**没有一家在客户端维护「window − reserve − system − dynamic − history ≡ window」这种全局 token 几何。**

---

## 1. 四家一览（修订）

| | 客户端是否有预算控制 | 口径 | 压缩决策在哪 | 配置暴露面 |
|---|---|---|---|---|
| **WorkBuddy** | **有，段级字符预算** | **字符**（20000 / 500 条 / 262144 字节） | agent 侧；客户端管协议与回显 | 2 个会话选项 + **0 个预算键** |
| **妙手** | 无 | 服务端给绝对 token | **不在分发包内** | 0 |
| **GenFlowPro** | 无 | 服务端下发压缩后消息 | 云端 | 0 |
| **智合AI** | 无 | 纯云端 | 云端 | 0 |

**最刺眼的是最后一列：四家加起来 2 个会话选项，0 个预算键。** 没有一家让用户配 `system_zone_tokens` 这类东西。

---

## 2. WorkBuddy —— 唯一有完整证据的一家

包：`/Applications/WorkBuddy.app/Contents/Resources/app.asar`（189 MB）
关键路径：`/node_modules/@genie/agent-harness/cli/dist-server/`（31 MB / 67 模块）、`/cli/dist/codebuddy-lite-wb.mjs`（14.4 MB）、`/main/node.js`（1.9 MB）

### 2.1 段级字符预算：每段一个上限，不是一个全局等式

`5357.cjs` 里一组相邻常量，是整份调研最核心的一段代码：

```js
var jl = 2e4,                                   // 20000 字符 —— project_layout 总字符预算
    Ml = 500, Nl = 500, Pl = 5,                 // 500 条目 / 500 顶层 / 扩展名摘要最多 5 种
    Fl = 1e4, Il = 3e3,                         // 扫描上限 10000 文件 / 超时 3000ms
    Ll = `[... Result too long, omitted]`,      // 超预算标记
    Rl = `<project_layout>\nBelow is a snapshot of the current file structure...\n`,
    zl = `<project_layout>\nBelow is a snapshot of the current workspace's file structure...\n`,
    Bl = `\n</project_layout>`,
    Ul = { maxFiles: Fl, timeoutMs: Il };

function createOutputBudget(e, t) {
  let n = t + 18 + 30 + 1 + 72 + 1;             // 固定开销：标签 + 提示语
  return {
    remainingChars:    Math.max(0, jl - n - (e?.chars   ?? 0)),
    remainingEntries:  Math.max(0, Ml - (e?.entries ?? 0)),
    remainingTopLevel: Nl,
    exhausted: !1
  }
}
```

两个配套判定：

```js
function canFitWholeLayout(e, t, n, r) {
  return r + [...e, t].join(` `).length + 18 + n <= jl     // 整块放得下就整块放
}

function pushLine(e, t, n) {
  if (n.remainingEntries <= 0 || n.remainingChars <= 0) return n.exhausted = !0, !1;
  let r = t.length + 1;
  return r > n.remainingChars ? (n.exhausted = !0, !1) : ...
}
```

**读法（本次调研最重要的发现）**：

- 预算单位是 **字符**，不是 token。这套代码里没有任何 tokenizer。
- 预算是**段内局部**的：`project_layout` 只约束自己那 20000 字符，不影响别的段。
- 三级降级：整块放得下 → 整块放；放不下 → 逐行压；还不行 → 打 `[... Result too long, omitted]` + `exhausted = true`。
- **`jl`/`Ml`/`Nl`/`Pl` 全是硬编码常量，不是配置项。** 用户改不了。

### 2.2 另外两个段级上限：专家人格 20000 字符，工具结果 256 KB

专家人格 prompt：

```js
var Jl = 2e4;
...
let l = c.slice(0, Jl);
return { state: `active`,
         text: renderPreparedActiveExpertReminder({ displayName: u, promptText: l,
                                                    promptFilePath: s,
                                                    truncated: c.length > Jl }),
         displayName: u }
```

注意 `truncated` 一路传给渲染层——**截断是显式上报的状态，不是静默发生的事**。

工具结果：

```js
if (safeJsonByteLength({ toolInput: n, toolResult: r }) <= 262144)
  return { toolInput: n, toolResult: r, truncated: t };

let i = compactToolResult(r);
if (t = !0, !(safeJsonByteLength({ toolInput: n, toolResult: i }) > 262144))
  return { toolInput: n, toolResult: i, truncated: !0 }
```

```js
function compactToolResult(e) {
  let t = Array.isArray(e.content) ? e.content : void 0;
  return { isError: e.isError === !0,
           content: t?.map(e => ({ type: t.type, mimeType: t.mimeType, ... })),
           structuredContentKeys: e.structuredContent && typeof e.structuredContent === `object`
                                    ? Object.keys(e.structuredContent) : [],
           _meta: { compacted: !0 } }
}
```

**读法**：工具结果超过 **262144 字节（256 KB）** 就不进上下文了，只留结构骨架 + `_meta.compacted = true`。数字硬编码，无配置项。

这直接回答了我们设计稿里悬着的「工具输出过大怎么办」——**按字节砍，砍完留结构，打标记**。不是算 token，不是调预算。

### 2.3 压缩是一次独立 LLM 调用，产物有固定外壳

压缩在客户端是**一等实体**，靠一组正则识别其形态（`codebuddy-lite-wb.mjs`）：

```js
var Ln = new Set([`compacting`, `completed`, `cancelled`, `limit-reached`]),   // 状态机，含次数上限
    Rn = /^\s*<compact-request\b/i,                                          // 压缩请求
    zn = /^\s*<conversation_history_summary\b/i,                             // 摘要产物
    Bn = /^\s*<cb_summary\b/i,                                               // 另一种摘要外壳
    Hn = /^\s*<system-reminder[^>]*data-role=["']compact-summary["']/i,      // 摘要以 reminder 注入
    Un = /^\s*Your task is to write a detailed and structured summary[\s\S]*<conversation_history_summary\b/i,
    Wn = [ /^(?:\s|\*)*Your ONLY output should be the\s+<conversation_history_summary>[\s\S]*<conversation_history_summary\b/i,
           /^(?:\s|\*)*Your task is to create a detailed summary of the conversation so far[\s\S]*<conversation_history_summary\b/i ],
    Gn = /^\s*Please continue with the conversation based on the summarized context above\b/i;
```

能反推出完整生命周期：

1. 触发方式之一是把 `<compact-request>` 作为一条消息发进去（`Rn`）。
2. agent 用**至少两种 prompt 变体**要摘要：`Your task is to write a detailed and structured summary…` 与 `Your task is to create a detailed summary of the conversation so far…`，后者额外要求 `Your ONLY output should be the <conversation_history_summary>`。
3. 摘要必须包在 `<conversation_history_summary>`（或 `<cb_summary>`）里。
4. 压缩完成后对话以 `Please continue with the conversation based on the summarized context above` 续接。
5. 摘要还可能以 `<system-reminder data-role="compact-summary">` 注入。

状态机 `Ln` 里的 **`limit-reached`** 是关键：**压缩有次数上限**，压到头不许再压。

配套 meta（`extractConversationFrameMeta`）：

```js
isCompactInternal:   readBoolean(t, `codebuddy.ai/isCompactInternal`, `isCompactInternal`),
compactType:         readString$6(t, `codebuddy.ai/compactType`, `compactType`),
compactStatus:       readCompactStatus$1(t),
compactCancelled:    hasMetaValue(t, `codebuddy.ai/compact-cancelled`, `compactCancelled`),
compactLimitReached: hasMetaValue(t, `codebuddy.ai/compact-limit-reached`, `compactLimitReached`),
```

### 2.4 压缩产物写成一对消息，天然活在既有时间线里

```js
{ id: randomUUID(), type: `message`, role: `user`, sessionId: t, timestamp: l>1 ? l-2 : Math.max(0,l-1),
  content: `/compact`,
  providerData: { agent: `compact`, isCompactInternal: !0, skipRun: !0 } }

{ id: randomUUID(), type: `message`, role: `assistant`, sessionId: t, timestamp: l>0 ? l-1 : l,
  parentId: e.id,
  content: [{ type: `output_text`,
              text: `<conversation_history_summary>\n<summary>\n${r}\n</summary>\n</conversation_history_summary>` }],
  providerData: { agent: `compact` } }
```

**读法**：压缩被伪装成「用户发了一条 `/compact`，助手回了一段摘要」。**不需要给消息模型加新类型**，压缩就自然活在既有时间线里，`isCompactInternal` / `skipRun` 让下游知道别当真实对话。

### 2.5 手动压缩是一个会话控制指令

```js
return e.clear = () => enqueueControl(`clear`),
       e.compact = () => enqueueControl(`compact`), e
```

```js
function readConversationSessionControl(e) {
  for (let t of e) { ... if (e === `clear` || e === `compact` || e === `goal`) return e }
}
```

三种会话控制：`clear` / `compact` / `goal`。

### 2.6 用量回传带分类，窗口由 agent 说

```js
if (t?.sessionUpdate === `usage_update`) {
  let e = number(t.used), r = number(t.size);
  e !== void 0 && (i.inputTokens = e, i.totalTokens = e);
  r !== void 0 && (i.contextWindow = r);                       // size 即窗口
  let a = record$7(n?.[`codebuddy.ai/usageByCategory`]);
  a && (i.byCategory = ...);
}
```

上层事件 `contextUsageChanged` 携带 `{ totalTokens, contextWindow, byCategory }`。ACP 里压缩另有独立更新类型：`compaction_update`（状态）与 `compaction_summary_chunk`（摘要流），实体为 `{compactionId, status, summary, error}`，状态枚举 `in_progress / completed / failed / cancelled`，同 id 折叠成一张卡。

### 2.7 触发用百分比，且是软选项；改了不当场生效

```js
function isSoftPromptConfigOption(e, t) {
  return e === `thought_level` ? t !== `disabled`
       : e === `context_window` || e === `preMessageCompactPct`
}
```

```js
this.configManager.attachContextWindowPendingApplyListener?.(e => {
  this.eventMachine.emitConfigUpdate({ conversationId: this.info.id,
                                       contextWindowPendingApply: e })
})
```

另有三个独立压缩驱动（feature flag）：`ContextSummaryAgent`（独立摘要 agent）、`enablePreMessageCompact`（请求前主动压）、`enableModelRequestedCompact`（模型主动要求压）。

### 2.8 模型目录里 `contextWindow` 有 1426 条

`5357.cjs` 中 `contextWindow` 出现 **1426 次**（同文件 `maxInputTokens` 18 次）。这是模型能力目录，`enrichLanguageModelFromCatalog` 只在字段缺失时回填：

```js
n.maxInputTokens === void 0 && i.contextWindow !== void 0 && (n.maxInputTokens = i.contextWindow)
```

### 2.9 历史淘汰按「条数 / 页」，与 prompt 预算解耦

```js
function runEvictRequestHistory(e, t = 2, n) {
  ... let s = Math.max(t, o), c = e.requestStore.evict(s);
  ... e.logSink(`lifecycle:evict-request-history`,
                { evicted: c, keepRecent: s, latestPage: ..., remaining: e.requestStore.size })
}
```

`pagingWindowRetainCount` 先把「当前分页窗口内的 request」标记为必须保留，再按条数淘汰。

**读法**：「存多少」和「发多少」是两个旋钮，不是同一个。

---

## 3. 妙手 —— 决策代码不在分发包内

包：`/Applications/妙手.app/Contents/Resources/app.asar`（413 MB），`package.json` → `"catpaw-moon"`

### 3.1 我依次排除了哪些地方

| 位置 | 大小 | 结论 |
|---|---|---|
| `/dist-electron/`（139 文件） | — | 只有事件**消费**与落库；`contextWindowTokens` 全目录仅 1 处，是字段白名单 |
| `/node_modules/@ee/agent-host/`（149 文件） | 15 MB | 纯编排：RPC + Pike 通道 + OpenClaw bridge；`rpc/contract.js` 里 `compact` 出现 **0** 次 |
| `/node_modules/@catpaw/agent-sdk/bin/catpaw-cli` | 77 MB | 是 **UI SDK** 打包结果——内含 iconify、cytoscape、zlib；`autoCompact` 两处都是 UI 文案 `"Auto compact is based on context usage."` |
| `/ep-cli/ep` | 16 MB | `ep` **2.2.1** 工具，`compact` 出现 **0** 次 |
| `/cli/catpaw-cli.js` | 310 KB | commander 命令行壳 |

`process-entry.js` 自述职责是「纯编排层 —— 只做依赖组装和流程串联」，其中一步是 `setupOpenClaw`。即 **agent 本体是 OpenClaw 运行时，其代码不在这份分发包里。**

### 3.2 能确证的只有协议形状

```js
compact_start:  new Set([`trigger`, `inputTokens`, `contextWindowTokens`, `threshold`]),
compact_end:    new Set([`trigger`, `summary`, `contextInfo`, `durationMs`]),
compact_failed: new Set([`trigger`, `reason`, `unifyCode`, `httpStatus`]),
```

```js
let u = typeof d.totalUsageTokens === `number` ? d.totalUsageTokens : void 0,
    f = typeof d.maxTokens === `number` ? d.maxTokens : void 0,      // 此处 maxTokens 指上下文上限
    p = nu(d.usageDistribution);
```

`trigger` 的取值在客户端没有枚举——由服务端决定。注意 `maxTokens` 在这里是**上下文上限**，与 WorkBuddy 的 `maxOutputTokens` 同名不同义，是一个真实的命名坑。

### 3.3 一条极有价值的实现注释

```js
// Context-compaction window. Set by `compact_start`, cleared by
// `compact_end` / `compact_failed`. While true, the model_* events the CLI
// emits belong to the summary-generation LLM call rather than to the user's
// conversation, so they must NOT be aggregated into an assistant bubble.
//
// Needed because the CLI gives compaction frames no distinguishing marker:
// a compact-phase `model_chunk` is byte-identical in shape to a normal one.
// The surrounding compact_start/compact_end pair is the only reliable signal.
compacting = !1;
```

```js
/**
 * `compact_start` — the CLI is about to spend ~20-40s generating a summary.
 */
handleCompactStart(e, r, t) { ... }
```

**三个可搬走的点**：压缩 = 另起一次 LLM 调用（20–40 秒）；压缩期流式帧与正常帧**逐字节同形**，只能靠 start/end 区间区分；摘要落地为 `role=user` + `subType=summary`。

---

## 4. GenFlowPro —— 客户端零实现

包：`/Applications/GenFlowPro.app/Contents/Resources/app.asar`（46 MB）

全量扫 39 MB 渲染层（907 文件）中所有 `threshold:` / `budgetTokens` / `tokenBudget` / `historyLimit` / `maxContextTokens` / `contextWindow`：

- 命中最多的是 `index-uaaK7UFu-D5CHGCbm.js`（7 处），逐一核对全是 **performance API 的 `threshold: 1e3`** 与 **虚拟滚动的 `virtualThreshold`**。
- `main.js` 里 `contextWindow: 0` / `tokenCount: 0` / `usage: 0`；3 处 `maxTokens` 来自 MCP SDK 的 `sampling/createMessage` schema。
- 压缩只是一个消息类型：`ContextCompacted: 'CONTEXT_COMPACTED'`，携带服务端下发的 `compacted_messages` 整体替换。

**读法**：服务端权威最彻底的形态——客户端连压缩后的历史长什么样都不参与决定。

---

## 5. 智合AI —— 代理壳，但有一段关键注释

包：`/Applications/智合AI.app/Contents/Resources/app.asar`（2.8 MB）

```json
{ "name": "zhihe-desktop", "version": "0.0.78",
  "description": "智合AI 桌面客户端 — Electron 壳（本地伺服现有 Web UI + 代理 /api 到云端 + 本地工作空间）",
  "dependencies": { "electron-updater": "^6.3.9" } }
```

`src/` 23 个文件，`token` 命中全是登录 token（`vault.js`），`context` 命中全是 `contextIsolation`。**无任何窗口逻辑。**

但 `src/clienthdr.js:97-99` 有一段值得全文引用：

```
* ⚠️ `ver=` 是给后台看板用的，绝不能进 system prompt。版本号每次发版都变，
* 一旦被谁顺手渲染进提示词，全体桌面用户就会在发版当天白白失效一次首轮 KV 前缀
* —— 那不报错，只表现为账单变贵。
```

并写明缓解手段：后端把它解析在**另一个函数里**，与渲染提示词的函数分离。

`src/sync.js:8`：`/api/workspace/manifest（后端存 Redis，注入 system prompt 让 AI 看见结构）`——把目录树注入 system prompt 是行业通行做法（与我们的 `workspace` 段同构），也正是前缀缓存的天然敌人。

---

## 6. 对我们方案的影响（重写）

### 6.1 最重要的一条：同行不做全局 token 几何，做段级字符预算

| | 我们的 v3 | WorkBuddy |
|---|---|---|
| 预算单位 | token | **字符** |
| 预算结构 | 全局恒等式 `w ≡ r+s+d+tools+h` | **每段各自一个上限，互不约束** |
| 段超预算 | 触发 §5 降级（整模型降级） | **该段自己截断 + 打标记，模型照常跑** |
| 数值来源 | 档位推导 | 硬编码常量 |
| 配置面 | 4 键 | **0 键** |

WorkBuddy 那三个上限（20000 字符 / 500 条目 / 262144 字节）**没有任何推导关系**，是三个独立经验值。换句话说：**它根本不维护"总和等于窗口"这个约束。** 它只保证**每一段都不会失控**，把「总和」交给模型自己报 `used/size`。

**建议**：保留 v3 的几何用于**判定模型是否可用**（`h < 2048` 才有意义），但**去掉"壳段超预算就降级整个模型"**（§3.4）。改成 WorkBuddy 那样：壳段有自己的字符上限，超了截断并上报 `truncated`，不牵连全局。这一条能同时消掉 §3.4 那张触发条件表和 §5 里的两行失败梯度。

### 6.2 `working_set_override` 该删

同行没有一个暴露"压缩后保留多少"的旋钮：WorkBuddy 只有 `preMessageCompactPct`（什么时候压），妙手只有服务端算好的 `threshold`（什么时候压）。**"压到什么程度"完全由实现决定，不给用户。**

v3 留了 `working_set_override` 作应急阀。按同行口径它没有存在理由——真要应急，该调的是「什么时候压」（`compact_trigger`），而那个已在档位里。

### 6.3 三处确认

| 我们的判断 | 同行证据 |
|---|---|
| 配置面越小越好 | 四家合计 2 个会话选项、**0 个预算键** |
| 预算不热生效 | `contextWindowPendingApply` 挂起到下一轮 |
| 几何只在唯一处计算 | 四家都没有"窗口几何校验器"这种东西 |

### 6.4 可直接借用的六个机制

1. **截断必须上报**：`truncated: c.length > Jl` 一路传到渲染层；`exhausted` / `_meta.compacted` 同理。截断不能静默。
2. **压缩伪装成一对消息**：`user: /compact` + `assistant: <conversation_history_summary>…`，加 `isCompactInternal` / `skipRun`。不用改消息模型。
3. **压缩状态机含 `limit-reached`**：压缩有次数上限，压到头要能停。我们目前没有这个概念。
4. **压缩期请求必须可标记**：妙手注释证明压缩期帧与正常帧同形，不标记会被下游误吞。给压缩请求打 `purpose=compaction`。
5. **用量按类别回传**：`byCategory` / `usageDistribution`，两家独立收敛到同一设计。
6. **压缩后要有明确续接语**：`Please continue with the conversation based on the summarized context above`。这是个容易漏的细节——摘要替换历史后，模型需要一句话知道该继续。

### 6.5 一条第三方背书

智合AI 那句「易变字段进 system prompt 会让全体用户当天失效一次首轮 KV 前缀，不报错只表现为账单变贵」——正是我们"壳段必须稳定"的原文证据，且点明失败模式是**静默劣化**。

---

## 7. 复现命令

脚本：`/tmp/asar_scan.py`（按 asar 头 offset 扫描，不解包）、`/tmp/asar_extract.py`（`get <app> <path>` / `ls <app>`）。

```bash
python3 /tmp/asar_extract.py ls WorkBuddy | head -40
python3 /tmp/asar_extract.py get WorkBuddy "/node_modules/@genie/agent-harness/cli/dist-server/5357.cjs"
python3 /tmp/asar_extract.py get 妙手 "/node_modules/@catpaw/agent-sdk/bin/catpaw-cli"
```

```bash
# WorkBuddy：段级预算常量
cd /tmp/asar_out && python3 -c "
t=open('5357.cjs',encoding='utf-8',errors='replace').read()
i=t.find('var jl=2e4'); print(t[i-300:i+900])"

# WorkBuddy：压缩协议
python3 -c "
t=open('codebuddy-lite-wb.mjs',encoding='utf-8',errors='replace').read()
i=t.find('detailed summary of the conversation'); print(t[i-2500:i+2500])"

# 妙手：确认 77MB 包是 UI SDK 而非 agent
python3 -c "
t=open('catpaw-cli','rb').read().decode('utf-8','replace')
for k in ('cytoscape','iconify','compact_start','threshold:'): print(k,t.count(k))"
```

智合AI 是未压缩源码，直接定位：`src/clienthdr.js:97-99`、`src/sync.js:8`。

---

## 8. 仍未证实的部分（诚实清单）

1. **WorkBuddy 压缩阈值的具体数值与比较代码**。`preMessageCompactPct` 是百分比，但默认值、以及「什么量除以什么」的比较逻辑**没找到**。客户端只做配置转发（`isSoftPromptConfigOption`），比较发生在 agent 侧，`compacting` 状态下的判定循环未定位。
2. **`limit-reached` 的上限是几次**。状态机有这个值，常量没找到。
3. **妙手的压缩决策代码完全不在分发包内**。agent 是 OpenClaw 运行时，`@ee/agent-host` 只做编排，`threshold` 的算法无从查证。
4. **四家的 system prompt 分区结构**。WorkBuddy 能确认 `project_layout` 段的预算，但整个 system prompt 由哪些段组成、各占多少，客户端看不到（agent 侧组装）。
5. **没有任何一家暴露"分区预算"给用户**。这一点是确证的（0 个预算键），不是"没找到"。
