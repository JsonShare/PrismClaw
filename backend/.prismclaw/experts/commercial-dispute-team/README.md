# 商事争议解决专家团

面向企业及商事主体之间的合同、股权、贸易、金融等复杂争议，由 8 个固定席位完成材料接入、事实重建、证据与检索、策略比较、程序期限、文书起草和反方复核。

- 主理人：`dispute-lead`（争议统筹专家）。
- 成员：`case-counsel`、`evidence-counsel`、`research-counsel`、`strategy-counsel`、`procedure-counsel`、`drafting-counsel`、`adversarial-review-counsel`。
- 所有 Agent、技能、参考资料、模板、脚本、头像和评测材料均位于本包；包自身不声明或依赖其他专家包，不读取中心模板库，也不向团外派发。用户当轮显式额外勾选的外部技能属于单独的用户授权选择，不是本团资产或运行依赖；严格 Scope 隔离是否开启由部署配置决定，本包不宣称已验收该模式。
- 单域任务直调对应成员；只有需要多阶段、多视角或独立复核时才进入完整 Workflow。
- 统一交接结构见 `references/handoff-schema.json` 与 `references/handoff-template.yaml`；最终交付结构见 `references/output-schema.md`。
- 离线评测入口为 `tests/cases.yaml`，高仿真案卷位于 `tests/fixtures/hengyuan-supply/`。

## 范围限制

本团只处理商事主体之间的复杂争议。普通个人婚姻家事、劳动和个人借贷，以及刑事辩护、行政诉讼，仅提示超出范围并建议另行选择合适入口，不自动转交、不模拟外部意见。涉外法律适用、上市公司、金融监管、复杂破产等专项事项只完成可独立完成的商事争议部分，其余列入律师专项复核。

所有法规、案例、期限计算和文书格式均须以实际取得的有效依据及受理机构要求复核。本包不承诺胜诉、保全过程、鉴定结果或执行回款；签署、提交、和解、上诉、保全和执行等高风险动作须由执业律师及当事人确认。

## 包内自检

在仓库根目录使用 conda `pyclaw` 环境：

```bash
conda run --no-capture-output -n pyclaw python backend/.prismclaw/experts/commercial-dispute-team/scripts/validate_package.py
conda run --no-capture-output -n pyclaw python -m unittest discover -s backend/.prismclaw/experts/commercial-dispute-team/tests -p "test_*.py" -v
```

这些检查只验证包结构、身份一致、资产路径和交接数据契约，不验证模型真实调用、检索工具可用性或法律结论正确性。
