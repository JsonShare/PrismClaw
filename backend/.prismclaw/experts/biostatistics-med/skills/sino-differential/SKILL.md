---
name: sino-differential
name_zh: 组间差异分析
description: >-
  对用户提供的 CSV 执行独立两组均数比较，保留完整病例例数、缺失排除、均值、均差、效应量、假设检验和 P 值。仅开放已实测的 Student t/Welch 路径；不支持多组、分类、配对、生存分析或未核实的复杂模型。
category: 医学科研
---

# 组间差异分析

在本包根目录执行；脚本只依赖随包代码和部署方已准备的 Python 环境，不读取会话共享数据桩或其他专家目录。

## 已验证调用

```bash
python skills/sino-differential/scripts/main.py \
  --session_id synthetic \
  --data_path examples/differential_synthetic.csv \
  --groupby_vars '["group"]' \
  --compare_vars '["value"]' \
  --test_type auto \
  --correction_method BH \
  --output_path /tmp/differential-results.json
```

`--data_path` 可指向任意用户指定 CSV；`--output_path` 必须显式给出，避免把结果写入默认会话目录。分组和结局列必须存在。每个“分组 × 结局”比较只使用这两列均不缺失的行，`excluded_missing` 报告因这两列缺失而排除的行数；不进行插补。

输出 JSON 包含 `n`、`excluded_missing`、`statistics`、`means`（适用时）、均差与置信区间（检验实现提供时）、正态性和方差齐性结果。P 值在 JSON 中可能为便于阅读的 `<0.001` 字符串，解释时必须同时查看原始统计量，不得把该字符串当成精确 P 值。

## 方法边界

- 当前只开放**独立两组连续结局的 Student t 或 Welch t**。`auto` 会检查正态性和方差齐性，但这些检查不证明研究设计正确；小样本、偏态或异常值需另行复核。
- 多组、分类结局、Mann-Whitney、Kruskal-Wallis、ANOVA、卡方/Fisher、配对和重复测量均未通过本包验收，脚本会停止而不是输出一个看似完成的结果。
- 多个结局或分组可逐次运行；只有明确检验族时才使用 BH/Bonferroni。当前合成校验只覆盖单次检验，不把旧校正实现视为完整验收。
- 不做回归、样本量计算、KM 曲线、Cox 或生存分析，不生成临床因果结论。

## 合成样例核对

`examples/differential_synthetic.csv` 是固定合成数据。`examples/verify_synthetic.py` 会调用真实 CLI，并将均值、例数、均差和线性回归结果与独立计算核对。运行验证不会在包内生成结果文件。
