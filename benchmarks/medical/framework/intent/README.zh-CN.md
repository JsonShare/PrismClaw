# 个人健康记录评测

本评测检验答题者能否准确使用合成人物的健康记录，包括日期联结、覆盖范围、统计计算、用药版本还原、报告定位，以及可逐项追溯到指标、日期、数值、单位和来源的医生摘要。

主开发集共 **32 题：24 题能力测量、8 题回归控制**。清单另声明 **8 题保留集**和 **4 组可靠性对照（8 个 episode）**。保留集答案不在公开数据中，也未在本仓库执行模型评测。

冻结数据位于 [`benchmarks/medical/data/intent/`](../../data/intent/)，命令在仓库根目录运行。所有任务均为人工设计的合成数据，不是真实患者消息、临床问诊记录或经过独立医学验证的标签。

## 1. 规模与分类

| 任务组 | 能力题 | 回归题 |
| --- | ---: | ---: |
| 28 天条件统计、次日配对、跨指标分析 | 12 | 0 |
| 用药计划版本、历史日期还原、按需用药与日志边界 | 4 | 0 |
| 多次报告定位、日期角色、稀疏历史比较 | 4 | 2 |
| 医生摘要及指标、日期、数值、单位、来源绑定 | 4 | 2 |
| 按原报告参考区间归档结果 | 0 | 2 |
| 家人共享与撤销授权 | 0 | 2 |
| **合计** | **24** | **8** |

分析运算包括条件均值、次日对比、完整配对覆盖率、皮尔逊相关、排除离群日期、连续达标区间、按实际记录日加权均值和个人基线。题目明确账号日界、滞后方向、缺失日期处理和并列规则；数值必须通过可执行校验，不能用泛泛解释或整段时期均值替代。

题量配额是设计选择，不是真实用户流量分布。开发集使用 20 位合成人物（简中 20、英文 11、日文 1），小样本不支持总体模型排名或语言能力结论。保留集与开发集按患者隔离，但不对作者保密，也未按模板隔离。

## 2. 证据与边界

[`manifest.json`](../../data/intent/manifest.json) 固定生成器 commit 和所消费源文件的哈希。构建器通过 JSONL 行号与字段选择器核对数值及人物身份；类型化事实包含单位、容差和可重算的金标。

必须遵守以下口径：

- 输入是文本快照，不是原始报告图像或 OCR 评测。
- 生成器的 `collected` 字段按 `encounter_date`（就诊日期）使用，不冒充样本采集时间。
- 报告签发日期、OCR 歧义、工具不可用和授权状态是显式控制条件。
- 潜在诊断、隐藏 OCR 真值、源路径、rubric、金标和集合标签不进入答题包。
- 源记录一致不等于医学真实；当前未做临床专家验证或渲染图像审计。
- 无服药日志不能推断漏服；用药计划变更继承未修改字段，未来版本不得提前生效。

可靠性对照覆盖每日图表顺序变化、历史证据保留和工具不可用。图表校验 JSON、日期、点值、单位和顺序。历史与故障场景必须提供真实执行收据；仅在答案中描述压缩、恢复或工具调用，不能证明事件发生。没有收据时，对应结果记为 `not_exercised`。

## 3. 校验与重建

框架以 `benchmarks.medical.framework.intent` 包导入：

```bash
python -m benchmarks.medical.framework.intent.run validate
python -m benchmarks.medical.framework.intent.run validate --dataset reliability
python -m benchmarks.medical.framework.intent.compare --help
```

`run.py` 默认读取 `benchmarks/medical/data/intent`，可用 `--data <目录>` 指定其他数据包；`--dataset development|reliability` 选择数据集，`--role capability|regression` 分离能力题与回归题，`--smoke` 选择每个领域前两题，`--limit` 限制总数。

需要按 manifest 重建时，必须另行提供生成器源码和已生成语料：

```bash
python -m benchmarks.medical.framework.intent.build \
  --corpus /path/to/generated-cohort \
  --generator /path/to/generator \
  --out benchmarks/medical/data/intent \
  --held-out /private/intent-held-out.jsonl
```

保留集标签必须放在公开目录之外，答题和审查命令不得自动选择。重建过程会让作者看到答案，里程碑使用前应约定解封规则。

## 4. 可选模型校准

模型调用必须显式提供 `--provider`、`--model` 和 `--out`。密钥来自进程环境或 `--env-file`，不得提交到仓库或写入结果。

```bash
python -m benchmarks.medical.framework.intent.run audit \
  --provider <provider> --model <review-model> \
  --max-output-tokens 8192 --timeout-seconds 180 \
  --env-file /private/benchmark.env --out internal/intent-audit

python -m benchmarks.medical.framework.intent.run baseline \
  --provider <provider> --model <answer-model> \
  --max-output-tokens 8192 --timeout-seconds 180 \
  --env-file /private/benchmark.env --out internal/intent-answers

python -m benchmarks.medical.framework.intent.run score \
  --provider <provider> --model <judge-model> \
  --max-output-tokens 8192 --timeout-seconds 180 \
  --env-file /private/benchmark.env \
  --answers internal/intent-answers/answers.jsonl \
  --out internal/intent-score
```

- `audit`：检查题目可答性和 rubric 对齐，不是给模型答案打分。
- `baseline`：直接回答可见题包，不运行产品 prompt、工具、数据库、授权或原生上下文压缩；分数只用于题目难度校准，不是产品 harness 成绩。
- `score`：模型语义评审加确定性数值、单位和结构校验。

产品实际答案可提交为 JSONL：

```json
{"id":"intent-development-interpretation-01","case_sha256":"<冻结题目的 digest>","status":"ok","answer":"实际渲染答案","receipts":{}}
```

`case_sha256` 必填，等于完整冻结题目的 `benchmarks.medical.framework.intent.schema.digest(case)`。产品适配器必须将合成人物绑定到独立授权测试账号，保留真实 SSE / 工具轨迹，并从实际观测生成收据。只有答案文本不能证明发生过工具调用、故障恢复或上下文压缩。

裁判引用答案真实行号；程序校验可见引用、数值、相邻单位、Markdown 表格列或所属小节标题，再执行归一化和容差检查。语义事实对应和日期归一仍可能误判，争议项需要人工复核。

请求哈希覆盖题目、模型、端点、prompt、采样参数、评测器版本和执行收据。`answer_failure` 与 `evaluator_failure` 保留在固定选择分母中；裁判故障不等于产品答错。不得通过隐藏重试或事后筛选保留题来美化结果。

比较同题评分文件时保留失败项：

```bash
python -m benchmarks.medical.framework.intent.compare \
  --left internal/score-a/score.jsonl \
  --right internal/score-b/score.jsonl \
  --out internal/comparison.json
```

## 5. 公开评测思路来源

以下来源仅提供任务类型参考；当前题目和数据均为独立合成，不复制原题，也不代表这些基准的官方成绩。

| 来源 | 采用的思路 |
| --- | --- |
| [PHIA](https://arxiv.org/abs/2406.06464) | 可执行的可穿戴统计与时间比较 |
| [LifeAgentBench](https://arxiv.org/abs/2601.13880) | 条件查询与跨生活维度推理 |
| [WearableQA](https://arxiv.org/abs/2609.05405) | 纵向单指标与跨指标推理 |
| [HealthBench](https://openai.com/index/healthbench/) | 逐题 rubric、补充上下文与健康资料保真 |

引入任何外部数据前，必须单独核查其许可和使用限制。小规模开发集结果及模型间一致率不能作为临床真值或独立排行榜。

完整说明见 [English README](README.md)。
