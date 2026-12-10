# 法律命题台账检查（唯一实现）

`source_ledger.py` 只依赖 Python 标准库，是两个相关法律专家包共用的唯一实现。另一团队包不保存副本，也不通过 Python import 跨包加载；需要时由该团队 agent 按自己的文档以独立进程执行本文件。

## 能检查什么

- 封闭 JSON 字段集合，拒绝已删除的旧别名；
- run、source/claim ID、source 引用和必填文本/定位；
- claim 类型、支持状态、引用相关性枚举和 unknown/assumption 的结构化措辞状态；
- 通过独立 `--receipt-map` 把 `source_id` 映射到本 run 的成功收据；
- 收据 `run_id/response_sha256/access_scope`、claim 引用定位；
- `delivery_locator` 非空，以及 `--delivery` 实际文件 SHA256 与台账 `delivery_sha256` 是否一致；不验证该定位是否指向真实章节或 claim 原文是否出现。

允许确定状态的访问范围只有 `provision_excerpt/full_text/content_excerpt`。`metadata_only/search_result_rows/citation_location_only/unknown`、缺少响应哈希、映射缺失或指向不存在/跨 run 收据均不能支撑 `supported/contradicted/mixed`。

无收据的 `unknown` 是合法降级结果：保留 `wording.status=qualified`，输出披露警告。`unrelated/indirect/unknown` 等弱引用若留在 unknown 中也只作警告，不代表命题得到支持。

## 不能检查什么

脚本**不读取或理解来源正文**，不能验证 URL/收据真伪、条文是否存在或现行有效、版本/时间适用、案例效力、引用是否真正支持命题，也不能判断 `relevance_status=direct` 是否属实。该字段是人工复核输入，不是语义证明。

`report_text` 不会被扫描；脚本不做中文关键词判断，也不证明实际交付正文与 unknown/assumption 一致。`wording.status` 只是结构化声明，仍需人工或显式研究验收核对。

脚本不能认证 `receipts` 与 `receipt-map` 是否由真实运行证据导出。若模型对这些文件也有写权限并整体伪造，离线校验无法识别。Task23 已从持久 `EvidenceRecord` 导出 receipts，并由评分器按唯一精确 locator 生成 map、在运行后调用本脚本；模型在运行中只生成 `outbox/ledger.json`，不应自行编造最终 map。

## 使用

```bash
conda run -n pyclaw python source_ledger.py path/to/ledger.json \
  --receipts path/to/receipt-export.json \
  --receipt-map path/to/receipt-map.json \
  --delivery path/to/report.md \
  --research \
  --output validation.json
```

`--research` 强制要求 receipts、receipt-map 和实际交付文件。省略 `--research` 时可检查没有证据文件的 unknown 草稿；若声明 supported/contradicted/mixed，仍须提供 receipts/map，且只要传入 `--delivery` 就会计算并核对哈希。脚本不核对 `source.locator` 是否出现在 `receipt.locators`，也不核对 `delivery_path` 与 `--delivery` 是否为同一路径；交付内容由实际文件哈希绑定。

模型台账只写 `source_id`，不得在 source、claim 或 ref 中写 `receipt_id`。映射格式为：

```json
{
  "run_id": "run-001",
  "source_id_to_receipt_id": {"source-001": "receipt-001"},
  "match_method": "locator_unique",
  "requires_human_review": true
}
```

`match_method=locator_unique` 表示导出器仅对规范化定位的唯一匹配生成映射；多义/无匹配不得映射。`requires_human_review=true` 不代表人工复核已经完成。

退出码：`0` 无错误（可有警告），`1` 校验失败，`2` 输入 JSON/文件读取或结果写入错误。

## 完成状态边界

这是显式研究任务按需调用的独立 CLI，**不是全局 completion contract/hook**，未修改 `src/prismclaw`。即使 `ok=false`，根运行仍可能被其他流程标记为 `complete_verified`；本脚本不能机械阻止该结果。只有显式研究验收、benchmark adapter 或研究 agent 按技能运行、采用并披露失败时，才形成相应研究交付约束。普通咨询不调用即不受影响。

## 自测

从 `legal-research` 包根运行：

```bash
conda run -n pyclaw python -m pytest tests/test_source_ledger.py -q
```

fixtures 中的法律材料、收据、响应哈希和映射全部为合成数据，不对应真实工具响应或法律依据。
