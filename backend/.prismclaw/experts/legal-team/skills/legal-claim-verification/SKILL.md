---
name: legal-claim-verification
description: 将显式研究交付的命题分为材料命题、用户陈述、假设和推断，绑定 source_id、条款/段落定位、独立运行收据映射与交付哈希，并披露 unknown 与弱相关依据。本包不复制脚本、不做跨包 Python import；唯一校验脚本由独立研究专家包提供。
---

# 团队研究命题绑定（复用唯一研究校验 CLI）

本技能用于 `research-counsel` 的**显式研究/核验交付**。普通单域咨询不建立台账、不调用脚本，也不受研究门禁影响。

## 数据职责

- 模型维护 `ledger.json`：顶层 `run_id/delivery_path/delivery_sha256/sources/claims`；source 使用 `id/title/locator`；claim 使用 `id/text/delivery_locator/claim_type/support_status/source_refs`。
- `claim_type` 为 `material/user_assertion/assumption/inference`；`support_status` 为 `unknown/supported/contradicted/mixed`；ref 使用 `source_id/locator/relevance_status`。
- 模型不得在 ledger 中自报 `receipt_id`。`receipt-export.json` 与 `receipt-map.json`（`run_id`、`source_id_to_receipt_id`、`match_method=locator_unique`、`requires_human_review`）必须由运行证据导出器生成；当前生产接线尚未提供，不能声称端到端已打通。
- 无本 run 合格收据、`response_sha256`、`provision_excerpt/full_text/content_excerpt` 范围、精确引用定位或 `direct` 复核相关性时，确定状态不能通过；应降级 `unknown`。unknown/assumption 必须使用 `wording.status=qualified`，并在正文披露。
- 未提供的公司内规、合同条款、仲裁材料或监管文件只能标 unknown/assumption；不得写成“不存在”“现行制度规定”或“已核验”。

完整 JSON 示例、字段封闭集合和人工复核清单以唯一研究校验脚本所在技能的说明为准；本包不复制第二份脚本或字段别名实现，也不跨包 import 其 Python 模块。

## 唯一执行路径

设 `<experts-root>` 为当前安装的专家包根目录，`LEDGER_SCRIPT` 为研究专家包中唯一 `source_ledger.py` 的绝对路径（具体包路径由 `research-counsel.md` 给出）。本包不复制实现、不跨包 import，仅启动独立进程。使用 conda `pyclaw` 执行：

```bash
conda run -n pyclaw python "$LEDGER_SCRIPT" \
  path/to/ledger.json \
  --receipts path/to/runtime/receipt-export.json \
  --receipt-map path/to/runtime/receipt-map.json \
  --delivery path/to/actual-report.md \
  --research \
  --output path/to/validation.json
```

本技能目录不保存该 Python 校验脚本，团队包内重复测试也已删除。不要通过 `sys.path`、跨包 import 或复制代码制造第二实现；只执行 `research-counsel.md` 指向的唯一 CLI 文件。

退出码 `0` 为无校验错误（可有警告），`1` 为证据/字段/交付绑定失败，`2` 为文件读写或 JSON 错误。失败时读取 `errors[].code/path`；证据不足就降级并披露，不能编造收据或映射。

## 严格限制

`relevance_status=direct` 是人工复核输入，不是语义证明。脚本不读取或理解原文，不验证来源真实性、条文相关性、效力、版本、完整性或法律适用，也不扫描 `report_text` 或正文语气。

该 CLI **没有注册通用 completion hook**。即使 `ok=false`，根运行也不一定无法标记 `complete_verified`；只有显式研究验收、benchmark adapter 或研究 agent 按技能运行、采用并披露结果时，才形成研究交付约束。团队主理人不得把“脚本通过”改写为“全部法律命题已核验”，也不得向其他专家包派发或转交；上述路径仅用于读取已安装的唯一共享校验资产。
