# 医学统计分析专家

目录 ID 与 Agent 名均为 `biostatistics-med`，分类为 `research / 医学科研`。

## 已随包提供

- `biomedical-statistics`：完整 scripts、references、requirements；覆盖描述、工作簿核查、单率精度样本量、t 检验、方差分析、多重比较、行向 Z 和其参考资料明确说明的森林图。
- `sino-differential`：仅开放独立两组连续结局的 Student t/Welch 路径，报告完整病例、缺失排除、均值、均差和效应量。
- `sino-regression`：仅开放固定变量 `enter` 的数值型线性回归与二分类 Logistic 回归。
- `sino-power`：仅开放两独立组均数比较的 1:1 优效性样本量正态近似。
- `examples/`：合成 CSV、方案、独立数值断言与一键校验脚本。

## 明确不支持

Cox、KM、log-rank 与生存数据分析；多组/分类/配对差异检验；多分类或有序 Logistic；混合模型、多重插补、ROC、因果推断；卡方与 log-rank 样本量；等效/非劣效和非均衡设计；独立结果解释器、期刊排版及 CSR 导出。旧代码中未开放的分支不构成支持承诺。

## 验证状态

`python -B examples/verify_synthetic.py` 已通过：差异分析及缺失排除、`enter` 线性/Logistic 系数对照独立 statsmodels、样本量取整、biomedical 核心 Welch 结果。另运行了脚本帮助、manifest、链接和独立性检查。未用真实研究数据验证，也未进行真实模型解释质量评分；第三方依赖未在本任务安装。
