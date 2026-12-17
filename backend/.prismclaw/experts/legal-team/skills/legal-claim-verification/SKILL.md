---
name: legal-claim-verification
description: 将显式研究交付的命题分为材料命题、用户陈述、假设和推断，绑定 source_id、条款/段落定位、独立运行收据映射与交付哈希，并披露 unknown 与弱相关依据。本包自带校验脚本，不读取或导入其他专家包的实现。
---

# 团队研究命题绑定（使用本包校验 CLI）

本技能用于 `research-counsel` 的**显式研究/核验交付**。普通单域咨询不建立台账、不调用脚本，也不受研究门禁影响。

## 数据职责

- 模型在本成员会话的 `$PRISMCLAW_OUTBOX_DIR/ledger.json` 维护台账：顶层 `run_id/delivery_path/delivery_sha256/sources/claims`；source 使用 `id/title/locator`；claim 使用 `id/text/delivery_locator/claim_type/support_status/source_refs`。交给主理人时按 handoff 协议列入 `artifact_refs`，不得把成员 outbox 冒称为 root outbox。
- `claim_type` 为 `material/user_assertion/assumption/inference`；`support_status` 为 `unknown/supported/contradicted/mixed`；ref 使用 `source_id/locator/relevance_status`。
- 模型不得在 ledger 中自报 `receipt_id`。正式 `--research` 校验所需的 `receipt-export.json` 与 `receipt-map.json` 必须由评测/编排侧的只读证据导出器生成；通用生产运行不自动生成它们。本包未接入 Task23 的 `requires_claim_ledger` 自动验收，不能声称该链路已覆盖团队包。
- 无本 run 合格收据、`response_sha256`、`provision_excerpt/full_text/content_excerpt` 范围、精确引用定位或 `direct` 复核相关性时，确定状态不能通过；应降级 `unknown`。unknown/assumption 必须使用 `wording.status=qualified`，并在正文披露。
- 未提供的公司内规、合同条款、仲裁材料或监管文件只能标 unknown/assumption；不得写成“不存在”“现行制度规定”或“已核验”。

完整 JSON 示例、字段封闭集合和人工复核清单以本包脚本及 `scripts/README.md` 为准；本包不跨包 import 或读取其他专家包的实现。

## 本包执行路径

脚本固定为本包 `${PRISMCLAW_PLUGIN_ROOT}/skills/legal-claim-verification/scripts/source_ledger.py`，该变量在技能加载时展开为本包绝对路径。解释器使用每次 bash 调用注入并校验的 `$PRISMCLAW_PYTHON`，不要依赖 conda：

```bash
"$PRISMCLAW_PYTHON" "${PRISMCLAW_PLUGIN_ROOT}/skills/legal-claim-verification/scripts/source_ledger.py" \
  "$PRISMCLAW_OUTBOX_DIR/ledger.json" \
  --delivery path/to/actual-report.md \
  --output "$PRISMCLAW_TMP_DIR/ledger-validation.json"
```

这是运行中可执行的草稿检查，省略 `--research/--receipts/--receipt-map`。正式研究后验收由具备只读 receipts/map 的评测或编排入口执行，并显式传入 `--research`、证据文件和实际 root outbox 交付；模型不得自行编造 receipts 或 map。

本包携带自己的 Python 校验脚本，源包 `tests/` 下另有契约测试；生产镜像按部署规则不复制测试目录。不要通过 `sys.path`、跨包 import 或 experts 根路径加载其他专家包的版本；只执行上述本包 CLI 文件。

退出码 `0` 为无校验错误（可有警告），`1` 为证据/字段/交付绑定失败，`2` 为文件读写或 JSON 错误。失败时读取 `errors[].code/path`；证据不足就降级并披露，不能编造收据或映射。

## 严格限制

`relevance_status=direct` 是人工复核输入，不是语义证明。脚本不读取或理解原文，不验证来源真实性、条文相关性、效力、版本、完整性或法律适用，也不扫描 `report_text` 或正文语气。

该 CLI **没有注册通用 completion hook**。即使 `ok=false`，根运行也不一定无法标记 `complete_verified`；只有显式研究验收、benchmark adapter 或研究 agent 按技能运行、采用并披露结果时，才形成研究交付约束。团队主理人不得把“脚本通过”改写为“全部法律命题已核验”，也不得向其他专家包派发或转交；上述路径仅用于执行本包自带的校验资产。
