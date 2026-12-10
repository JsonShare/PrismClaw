---
name: sino-regression
name_zh: 回归分析
description: >-
  对数值型结局和预测变量执行线性或二分类 Logistic 回归，输出完整病例数、系数、95%CI、P 值、模型拟合和已执行诊断。已核对 enter 固定变量路径；不提供 Cox、生存分析、多分类回归、自动编码或缺失插补承诺。
category: 医学科研
---

# 回归分析

在本包根目录执行。脚本和依赖均在本包内解析，不读取其他专家包或共享数据桩。

## 线性回归

```bash
python skills/sino-regression/scripts/main.py \
  --session_id synthetic \
  --data_path examples/regression_linear_synthetic.csv \
  --method linear --outcome_var outcome \
  --predictor_vars age,treatment \
  --selection_method enter \
  --output_path /tmp/linear-results.json
```

## Logistic 回归

```bash
python skills/sino-regression/scripts/main.py \
  --session_id synthetic \
  --data_path examples/regression_logistic_synthetic.csv \
  --method logistic --outcome_var outcome \
  --predictor_vars age,treatment \
  --selection_method enter \
  --output_path /tmp/logistic-results.json
```

输入列必须为数值型。既有 0/1 结局保留原方向；其他恰好两个非缺失值的结局按较小值为 0、较大值为 1，并在日志中说明。三个及以上类别、字符串分类变量、时间至事件结局均停止，不自动作未经确认的哑变量或日期编码。

`enter` 保留 `predictor_vars` 与 `forced_covariates` 指定的全部变量，不先按单因素 P 值筛掉变量。`stepwise_forward`、`backward` 和单因素筛查结果只能作为探索性输出，不能冒充预设主分析；本包样例验收针对 `enter`。

模型按本次指定变量完整病例分析，`n` 与 `excluded_missing` 分别报告纳入和排除行数，不进行插补。解释时检查事件数/变量数、收敛、共线性、影响点和样本量；Logistic 的 OR 与区间在分离、稀疏数据或完全分离时可能异常巨大，必须提示模型不稳定，不得把数值直接当成可靠临床效应。

## 不支持项

不提供 Cox、KM、log-rank 或其他生存分析，不支持多分类/有序 Logistic、混合效应、工具变量、倾向评分或因果推断。脚本输出的 AUC、Hosmer–Lemeshow、VIF 等只是相应计算结果，不证明模型验证、预测性能或因果关系。

`examples/verify_synthetic.py` 使用独立 statsmodels 公式拟合核对上述两个 `enter` 样例的系数。验证仅覆盖合成数据，不构成真实研究数据或所有模型选项的质量验收。
