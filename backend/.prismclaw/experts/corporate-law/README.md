# 公司股权专家

处理股东合作、股权比例、出资与代持、章程、分红、股权转让、股东退出、公司决议和实体合规。

- 类型：Agent 型（`expertType: agent`）
- Agent：`agents/corporate-law.md`
- 技能：`board-minutes`、`commercial-review-workflow`、`corporate-governance-workflow`、`corporate-law-playbook`
- 模板：本包 `references/templates/`，由中心库按商事合同、企业函件和委托授权分类编译；运行时不读取中心目录或其他专家包。
- 头像：`avatars/expert.png`

## 边界

收购、投资入股、完整数据室尽调、交易谈判和交割不属于本包交付承诺，由用户另行选择并购交易专家。本包不保留运行时跨包调用或旧并购流程兼容入口。

所有公司治理文件均为草稿，须结合公司类型、章程、现行公司法和登记要求由执业律师复核。
