---
name: sino-power
name_zh: 两样本均数比较样本量规划
description: >-
  按两独立样本均数比较的正态近似公式，计算 1:1、优效性设计在指定 Cohen d、alpha、power 和失访率下的每组样本量，并给出效应量敏感性表。不支持卡方、log-rank、等效/非劣效、非均衡分配或事后效能承诺。
category: 医学科研
---

# 两样本均数比较样本量规划

在本包根目录执行：

```bash
python skills/sino-power/scripts/main.py \
  --session_id synthetic \
  --test_method two_sample_ttest \
  --design_type superiority \
  --effect_size 0.5 --alpha 0.05 --power 0.8 \
  --group_ratio 1:1 --loss_to_followup 0.15 \
  --output_path /tmp/power-results.md
```

公式为 `n per group = ceil(2 × (z_(1-alpha/2) + z_power)^2 / d^2)`；失访补偿按每组 `ceil(n / (1-loss))`，总入组量为两组补偿后之和。敏感性表只改变效应量和失访率，不重新选择检验方法。

## 必须说明的假设

- 两组独立、结局近似连续且方差相等；公式使用双侧 alpha 和正态近似，不是对所有小样本或偏态分布的精确检验效能保证。
- `effect_size` 是正数 Cohen d（两组均数差除以合并标准差的绝对值）。依据来自文献或预试验时须记录来源、人群和测量口径；默认值或“中等效应”不能替代临床依据。
- 15% 只是 CLI 默认值，不是用户研究的既定事实；应允许按实际随访情况修改。
- 结果是初步规划草稿，正式方案还需核对主要终点、分析集、脱落定义、中心效应、依从性和统计方法。

## 不支持项

当前 CLI 明确拒绝 `chi_square`、`logrank`、`equivalence`、`non_inferiority`、非 1:1 比例、非法 alpha/power 和非法失访率。不得把旧版脚本中未复核的率比较、生存分析、等效/非劣效或非均衡公式写成已支持能力，也不提供“事后 power 已证明效应存在”的解释。
