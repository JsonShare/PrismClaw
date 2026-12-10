# 患者告知专家

- 包 ID / Agent：`patient-education-med`
- 展示名：患者告知专家
- 分类：`clinical` / 临床诊疗
- 类型：单 Agent，`expertType = agent`

## 交付范围

1. 检查报告的通俗解释草稿。
2. 医生已确认病情的患者版说明。
3. 复诊、检查前准备、相关注意事项和危急症状提醒草稿。

只忠实转换医生明确确认并指定用于起草的事实；未知或未经确认的信息留填写位、列为医生核对项，不新增诊断、疗效、检查结果、处方决定和固定时限。重大风险、危急症状、复诊要求及行动条件不得因通俗化或压缩篇幅而弱化、删除。

## 包内资产

- `.plugin/plugin.json`：清单、分类、标签和恰好 3 条快捷问题。
- `agents/patient-education-med.md`：专家边界、输出和复核契约。
- `skills/medical-patient-education/SKILL.md`：任务入口和事实纪律。
- `skills/medical-patient-education/references/report-and-follow-up.md`：报告、病情、复诊与检查草稿结构。
- `skills/medical-patient-education/references/detailed-patient-workflow.md`：完整工作流、缺口和降级处理。
- `skills/medical-patient-education/references/brief-and-single-page.md`：短话术、单页和渲染输入契约。
- `skills/medical-patient-education/references/patient-release-checks.md`：事实、语言、风险和成品检查。
- `skills/medical-patient-education/references/workflow-and-output.md`：输出结构、篇幅、隐私和质量要求。
- `skills/medical-patient-education/references/card-renderer.md`：大字卡脚本使用边界。
- `skills/medical-patient-education/scripts/render_reading_card.py`：普通 A4 阅读卡渲染，与同目录 `render_cards.py` 一起使用。
- `skills/medical-patient-education/scripts/render_cards.py`：大字图示卡渲染。
- `skills/medical-patient-education/assets/single-page-card.html`：可编辑单页模板。
- `avatars/expert.png`：专家头像。
- `LICENSE`：随包许可证文本。

## 运行依赖与限制

卡片脚本使用 Python 标准库和已安装的 Pillow，不自动安装依赖。脚本只负责排版与溢出检查，不提供医学事实、复诊时间、剂量或风险规则；输出仍须回读实际文件并由医生确认。未执行真实模型生成、样例医学评分或图片/PDF 渲染验收。

本包运行资产均位于包内，不依赖其他专家包的 Agent、技能、脚本、模板或参考资料。
