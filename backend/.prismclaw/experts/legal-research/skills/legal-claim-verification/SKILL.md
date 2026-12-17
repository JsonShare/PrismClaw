---
name: legal-claim-verification
description: 将显式研究交付中的命题分为材料命题、用户陈述、假设和推断，绑定 source_id、条款/段落定位、独立运行收据映射与交付文件哈希，并披露 unknown 与弱相关依据。用于研究报告交付前的离线溯源检查；不判断条文真实相关性、法律效力或正文语气。
---

# 结论绑定、收据映射与受限披露

本技能只用于**显式研究/核验交付物**。普通咨询不建立 ledger、不运行脚本，也不受本技能的机械检查影响。

目标是让复核者从每个关键命题回到来源目录、具体定位和本 run 的成功收据。脚本只核对这些字段和外部映射是否满足约定，**不读取或理解原文，不证明来源真实、相关、完整、现行有效，也不判断法律适用**。

## 1. 拆分命题并诚实分类

每个 claim 必须填写 `claim_type`：

- `material`：需要材料、法规、案例或比较依据支持的实质性命题；
- `user_assertion`：用户或其提供材料中的陈述，不等于已被官方来源证实；
- `assumption`：为推进分析而明确采用的假设；
- `inference`：基于已列材料的逻辑推断，不冒充来源原文。

`support_status` 只能是 `unknown/supported/contradicted/mixed`。无合格收据、只有搜索摘要、403/错误/超时/no_hit、只有来源 ID、引用定位缺失、`relevance_status` 不是 `direct` 或交付未绑定时，不得写 `supported/contradicted/mixed`；应降级 `unknown` 并披露缺口。`contradicted/mixed` 与 `supported` 一样需要真实收据和定位，不能用来绕开证据要求。

`relevance_status` 只能由实际阅读材料的复核者填写 `direct/indirect/unrelated/unknown`。它是**人工复核输入**，不是脚本从正文推断出的语义结论。`direct` 也不表示条文有效、适用或足以支持法律结论。

## 2. 模型台账只写 source_id，不自报 receipt_id

在授权输出目录保存 `ledger.json`。正式研究先在根会话 `outbox/` 写入非空 Markdown 报告，再保存根会话 `outbox/ledger.json`；`tool_results/sources.json` 只是检索工作记录，不能替代这两个交付文件。`delivery_path` 必须与实际报告完全对应，报告修改后重新计算哈希。`run_id` 必须原样使用 bash 环境变量 `$PRISMCLAW_REQUEST_ID`（例如先运行 `printf '%s' "$PRISMCLAW_REQUEST_ID"`），不得自行编造研究编号、批次名或报告日期；该变量是请求关联 ID，不是子代理数据库 run id。没有该变量时不要猜测 run_id，应保留缺口并披露：

```json
{
  "run_id": "$PRISMCLAW_REQUEST_ID 的实际值",
  "delivery_path": "outbox/research.md",
  "delivery_sha256": "sha256:实际交付文件哈希",
  "sources": [
    {
      "id": "source-001",
      "title": "实际取得的材料名称",
      "locator": "实际读取工具响应中的规范 path、URL、记录号或案卷位置"
    }
  ],
  "claims": [
    {
      "id": "claim-001",
      "text": "报告中的命题",
      "delivery_locator": "research.md#第二节/段落标识",
      "claim_type": "material",
      "support_status": "supported",
      "source_refs": [
        {
          "source_id": "source-001",
          "locator": "第二编第三章第X条，或节选文本 P12 第2段",
          "relevance_status": "direct"
        }
      ],
      "wording": {"status": "categorical"}
    }
  ],
  "gaps": [],
  "failed_attempts": []
}
```

字段是封闭集合；契约外字段不会被读取，出现即为 `unexpected_field`。

- 顶层必填：`run_id/delivery_path/delivery_sha256/sources/claims`；可选 `gaps/failed_attempts/report_text`。
- source 只接受 `id/title/locator`；不得把模型自报的 `receipt_id` 写入 source、claim 或 ref。
- 使用工具路径作为 `source.locator` 时，必须原样复制实际读取正文响应中的规范 `path`，不能换成该响应里多个条文共用的官方 URL；URL 可写入报告的来源说明。一个 source 对应一个实际正文读取对象：优先使用具体条款 `.md` 或单份文书路径，不为整部法、多个条款或多次不同范围调用共用目录路径。跨多个条款的命题拆成原子 claim，分别引用各条款 source；否则同一目录同时命中搜索、列表或全文收据时不能形成唯一映射。
- claim 必填 `id/text/delivery_locator/claim_type/support_status/source_refs`；`wording` 可按下方规则填写。
- ref 只接受 `source_id/locator/relevance_status`，且 `source_id` 必须解析到 `sources[].id`。
- `report_text` 即使提供也不会被扫描或理解；不要用它声称脚本已核对正文。

### 未知、假设与措辞

`support_status=unknown` 或 `claim_type=assumption` 时，必须写：

```json
"wording": {"status": "qualified"}
```

此时 `categorical/verified/authority_confirmed` 会被拒绝。`wording.status` 只接受 `qualified/categorical/verified/authority_confirmed`，它是结构化复核声明，不是正文语气检测。脚本不扫描中文或其他语言的确定性词语；正文是否真正使用“待核验/假设/未提供”等限定，仍须人工或显式研究验收复核。

无引用的 unknown 是合法的受限状态，会产生 `claim_without_receipt` 与 `unknown_claim_disclosure` 警告。保留摘要、无关全文等弱引用时也只产生警告，但必须在正文披露；不得把这些警告解释为“已支持”。

## 3. receipts 与 receipt-map 必须来自运行证据侧

除模型台账外，准备两个**不是模型凭记忆编写**的 JSON：

`receipt-export.json`：

```json
{
  "run_id": "run-实际运行ID",
  "receipts": [
    {
      "receipt_id": "receipt-001",
      "run_id": "run-实际运行ID",
      "access_scope": "provision_excerpt",
      "response_sha256": "sha256:真实响应摘要",
      "locators": ["真实工具响应中的定位"]
    }
  ]
}
```

`receipt-map.json`：

```json
{
  "run_id": "run-实际运行ID",
  "source_id_to_receipt_id": {
    "source-001": "receipt-001"
  },
  "match_method": "locator_unique",
  "requires_human_review": true
}
```

当前 map 顶层必须标记 `match_method=locator_unique` 和布尔 `requires_human_review`；只有唯一匹配的 source 才写入，多义/无匹配项省略并保留缺口。map 由运行证据导出器把模型使用的 `source_id` 映射到真实收据。校验器只信任 `--receipt-map` 与 `--receipts` 的交叉一致性，**不接受模型在 ledger 内自报 receipt_id**。最终 map 在运行结束后生成；模型不需要也不能在运行中伪造它，正式研究校验由评测/编排侧执行。

允许确定状态的 `access_scope` 只有 `provision_excerpt/full_text/content_excerpt`。`metadata_only/search_result_rows/citation_location_only/unknown` 均不足；缺少 `response_sha256`、收据不属于本 run、map 指向不存在的收据也不足。收据中的 `locators` 是导出证据；claim ref 的 `locator` 仍须单独填写到条款/段落。

**接线边界**：Task 23 研究适配器可在运行结束时从持久化 `EvidenceRecord` 只读生成 `source-receipts.json` 与 `receipt-export.json`，receipt ID 为 `evidence_id:index`，不向通用 `SourceEvidence` 添加法律台账字段。其 `build_receipt_map` 只在 `provision_excerpt/full_text/content_excerpt` 正文收据中，对 source.locator 与 receipt.locators 规范化后的唯一精确匹配生成映射；搜索摘要和元数据不参与支持性映射，也不与正文竞争唯一性。无匹配或多个正文匹配保留给人工，不做模糊洗白。当前自动后验收只对显式设置 `requires_claim_ledger=true` 的案例启用，且研究适配器固定加载 `legal-research` 副本；这不代表每个研究案例、其他专家包或通用生产运行都会自动执行。其他入口若要使用 `--research`，必须提供同等的只读证据导出，并确保被测模型不能改写 receipts/map。若模型同时能伪造 ledger、receipts 和 map，离线校验无法识别整体伪造；不得把“格式上有映射”说成真实工具调用或命题相关性已证明。

## 4. 运行本包脚本

本包实现位于本技能目录下的 `scripts/source_ledger.py`，只依赖 Python 标准库；其他专家包可以维护各自的独立副本。模型在运行中必须先保存 `$PRISMCLAW_OUTBOX_DIR/ledger.json`（即本会话 `outbox/ledger.json`）并执行不带 `--research/--receipts/--receipt-map` 的草稿检查；字段、定位和哈希错误必须修正。由于运行时 map 尚未生成，`supported` 命题出现的收据类错误只能留作待正式校验，不得伪造 map 或机械降级。正式 `--research` 模式由评测/编排侧在运行后使用只读 receipts、自动 map 和实际 root outbox 交付执行，必须同时提供 receipts、map 和实际交付文件。如果只有来源清单而没有 ledger，或 ledger 指向的报告不是 root outbox 中的实际文件，必须继续补正或明确报告失败，不得用文本说明掩盖缺失：

```bash
"$PRISMCLAW_PYTHON" "${PRISMCLAW_PLUGIN_ROOT}/skills/legal-claim-verification/scripts/source_ledger.py" path/to/ledger.json \
  --receipts path/to/runtime/receipt-export.json \
  --receipt-map path/to/runtime/receipt-map.json \
  --delivery path/to/actual-research.md \
  --research \
  --output path/to/validation.json
```

其中 `${PRISMCLAW_PLUGIN_ROOT}` 会在技能正文加载时展开，`$PRISMCLAW_PYTHON` 由每次 bash 调用注入。运行中的草稿检查省略 `--research/--receipts/--receipt-map`，并将输出写到 `$PRISMCLAW_TMP_DIR`，不要把验证结果冒充交付物。

- `--delivery` 计算实际文件 SHA256，并要求与 `delivery_sha256` 一致；交付变化后必须重建台账。
- 非 `--research` 可用于没有收据文件的 unknown 草稿检查；若仍声明确定状态，仍须提供 receipts/map，且传入 `--delivery` 时会核对哈希。`--research` 额外强制要求 receipts、map 和实际交付文件，正式研究不得省略。
- 退出码：`0` 无错误（可有警告），`1` 校验失败，`2` 输入/输出文件错误。
- 读取结果中的 `errors[].path/code`；证据不足时把命题降级 unknown、补全限定措辞和缺口披露后重跑，而不是编造 receipt_id 或映射。

## 5. 人工复核与交付限制

脚本通过后仍须逐项检查：

1. 报告与 ledger 中同一 claim 的原文、支持状态、条号、款项目、案号、引文和数量表述是否一致；`delivery_locator` 是否指向真实对应段落。哈希一致不代表内容一致，不能保留报告与台账之间“四种/五种”等互相矛盾的表述；
2. 法规版本、效力、施行/过渡及行为时适用是否由法律复核确认；
3. 事实要件、假设分支和材料缺口是否混淆；
4. 相反依据、裁判分歧、地方差异和覆盖范围是否披露；
5. 正文与台账的 unknown/assumption 是否一致，未提供的公司内规、合同条款或案卷是否被写成“没有”“现行制度规定”或“已核验”。

**没有通用完成门禁**：本脚本不注册全局 completion contract，也不修改 `src/prismclaw`。即使 `ok=false`，根运行仍可能被其他流程标记为 `complete_verified`；脚本本身不能机械阻止该状态。只有显式研究验收、benchmark adapter 或研究 agent 按本技能运行 `--research`、读取结果并披露失败时，才形成相应研究交付约束。普通咨询不调用即不受影响。

最终交付应列出关键命题的 source_id、条款/段落定位、支持状态、缺口和待律师复核事项；不得宣称脚本通过等于来源真实、全文完整、现行有效或法律结论正确。
