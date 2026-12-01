---
template_code: sale-contract
name: 买卖合同
category: contract
mode: traditional
dispute_type: 买卖合同
court_level: null
version: "1"
legal_basis:
  - ref: 中华人民共和国民法典
    effective_from: 2021-01-01
    expires_at: null
review_by: 2027-01-01
owner: contract-law
instruction: 生成买卖合同时按本模板结构收集当事人、标的物、数量价款、交付验收、付款安排与违约责任。
fields:
  - key: seller_name
    label: 出卖人（甲方）姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 10
    span: 1
  - key: seller_id
    label: 出卖人证件号/统一社会信用代码
    type: text
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 20
    span: 1
  - key: seller_address
    label: 出卖人住所
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 30
    span: 2
  - key: buyer_name
    label: 买受人（乙方）姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 40
    span: 1
  - key: buyer_id
    label: 买受人证件号/统一社会信用代码
    type: text
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 50
    span: 1
  - key: buyer_address
    label: 买受人住所
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 60
    span: 2
  - key: goods_name
    label: 标的物名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 70
    span: 1
  - key: goods_spec
    label: 规格型号
    type: text
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 80
    span: 1
  - key: goods_quantity
    label: 数量
    type: number
    required: true
    options: []
    validate:
      min: 0
      message: 数量应为正数
    visibleWhen: null
    sortNo: 90
    span: 1
  - key: goods_unit
    label: 计量单位
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 100
    span: 1
  - key: unit_price
    label: 单价（元）
    type: number
    required: true
    options: []
    validate:
      min: 0
      message: 单价应为非负数
    visibleWhen: null
    sortNo: 110
    span: 1
  - key: total_amount
    label: 合同总价（元）
    type: number
    required: true
    options: []
    validate:
      min: 0
      message: 总价应为非负数
    visibleWhen: null
    sortNo: 120
    span: 1
  - key: delivery_date
    label: 交付日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 130
    span: 1
  - key: delivery_place
    label: 交付地点
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 140
    span: 1
  - key: payment_method
    label: 付款方式
    type: select
    required: true
    options:
      - value: 一次性支付
        label: 一次性支付
      - value: 分期支付
        label: 分期支付
    validate: {}
    visibleWhen: null
    sortNo: 150
    span: 1
  - key: payment_schedule
    label: 付款安排
    type: textarea
    required: false
    placeholder: 分期支付时列明各期比例、金额与时间节点
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 160
    span: 2
  - key: quality_standard
    label: 质量标准
    type: textarea
    required: false
    placeholder: 填写国家标准、行业标准或双方约定的特殊标准
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 170
    span: 2
  - key: acceptance_period
    label: 验收期限
    type: text
    required: true
    placeholder: 如货到后七日内
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 180
    span: 1
  - key: breach_liability
    label: 违约责任
    type: textarea
    required: true
    placeholder: 列明逾期交货、逾期付款、质量不合格的违约金或损失赔偿计算方式
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 190
    span: 2
  - key: dispute_resolution
    label: 争议解决方式
    type: select
    required: true
    options:
      - value: 诉讼
        label: 诉讼
      - value: 仲裁
        label: 仲裁
    validate: {}
    visibleWhen: null
    sortNo: 200
    span: 1
  - key: arbitration_body
    label: 仲裁机构
    type: text
    required: false
    placeholder: 选择仲裁时填写明确的仲裁委员会
    options: []
    validate: {}
    visibleWhen:
      key: dispute_resolution
      equals: 仲裁
    sortNo: 210
    span: 1
  - key: contract_date
    label: 签订日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 220
    span: 1
  - key: seller_sign
    label: 出卖人（签章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 230
    span: 1
  - key: buyer_sign
    label: 买受人（签章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 240
    span: 1
---

# 买卖合同

**出卖人（甲方）：**{{seller_name}}（{{seller_id}}），住所：{{seller_address}}。

**买受人（乙方）：**{{buyer_name}}（{{buyer_id}}），住所：{{buyer_address}}。

甲乙双方依据《中华人民共和国民法典》及相关法律规定，本着平等自愿、诚实信用的原则，就甲方向乙方出售货物事宜，经协商一致订立本合同。

## 第一条 标的物

甲方向乙方出售 {{goods_name}}，规格型号 {{goods_spec}}，数量 {{goods_quantity}} {{goods_unit}}。

## 第二条 价款

单价人民币 {{unit_price}} 元，合同总价人民币 {{total_amount}} 元（大写金额以人民币中文大写为准）。该价款包含/不包含运输、包装、税费，具体以双方书面确认的报价单为准。

## 第三条 交付

甲方应于 {{delivery_date}} 前将标的物交付至 {{delivery_place}}。运输及装卸责任由双方按交易约定承担，风险自交付时起转移。

## 第四条 验收

乙方应在 {{acceptance_period}} 内完成验收。标的物质量应符合 {{quality_standard}}；验收不合格的，乙方应在上述期限内书面通知甲方，甲方负责修理、更换或退货。

## 第五条 付款

付款方式为 {{payment_method}}。具体付款安排：{{payment_schedule}}。

## 第六条 违约责任

{{breach_liability}}

[VERIFY:违约金过高或过低时可请求法院或仲裁机构调整；损失赔偿范围须符合可预见规则]

## 第七条 争议解决

因本合同发生的争议，双方应协商解决；协商不成的，按以下方式处理：{{dispute_resolution}}。

{{arbitration_body}}

[VERIFY:仲裁条款须明确具体的仲裁委员会，避免因机构约定不明导致条款无效]

本合同一式两份，甲乙双方各执一份，自 {{contract_date}} 起生效。

出卖人（签章）：{{seller_sign}}

买受人（签章）：{{buyer_sign}}

> 来源说明：本模板依据中国法律文书实践与现行法律规定独立编写，未复制任何第三方模板正文；法规以最新有效发布版本为准。
