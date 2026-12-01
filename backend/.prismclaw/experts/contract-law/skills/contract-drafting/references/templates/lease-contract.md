---
template_code: lease-contract
name: 租赁合同
category: contract
mode: traditional
dispute_type: 租赁合同
court_level: null
version: "1"
legal_basis:
  - ref: 中华人民共和国民法典
    effective_from: 2021-01-01
    expires_at: null
review_by: 2027-01-01
owner: contract-law
instruction: 生成租赁合同时按本模板结构收集出租人与承租人、租赁物、租期、租金押金、维修转租与违约责任。
fields:
  - key: lessor_name
    label: 出租人（甲方）姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 10
    span: 1
  - key: lessee_name
    label: 承租人（乙方）姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 20
    span: 1
  - key: property_location
    label: 租赁物坐落
    type: text
    required: true
    placeholder: 填写详细地址或存放地点
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 30
    span: 2
  - key: property_area
    label: 面积（平方米）
    type: number
    required: false
    options: []
    validate:
      min: 0
      message: 面积应为非负数
    visibleWhen: null
    sortNo: 40
    span: 1
  - key: property_description
    label: 租赁物描述
    type: textarea
    required: true
    placeholder: 描述租赁物状况、附属设施与交付状态
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 50
    span: 2
  - key: lease_term
    label: 租赁期限
    type: text
    required: true
    placeholder: 如三年
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 60
    span: 1
  - key: lease_start
    label: 起租日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 70
    span: 1
  - key: lease_end
    label: 到期日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 80
    span: 1
  - key: monthly_rent
    label: 月租金（元）
    type: number
    required: true
    options: []
    validate:
      min: 0
      message: 租金应为非负数
    visibleWhen: null
    sortNo: 90
    span: 1
  - key: deposit
    label: 押金（元）
    type: number
    required: true
    options: []
    validate:
      min: 0
      message: 押金应为非负数
    visibleWhen: null
    sortNo: 100
    span: 1
  - key: payment_cycle
    label: 租金支付周期
    type: select
    required: true
    options:
      - value: 月付
        label: 月付
      - value: 季付
        label: 季付
      - value: 半年付
        label: 半年付
      - value: 年付
        label: 年付
    validate: {}
    visibleWhen: null
    sortNo: 110
    span: 1
  - key: use_purpose
    label: 租赁用途
    type: text
    required: true
    placeholder: 如住宅居住、办公或仓储
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 120
    span: 1
  - key: maintenance
    label: 维修责任
    type: textarea
    required: false
    placeholder: 约定出租人与承租人各自承担的维修范围与费用
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 130
    span: 2
  - key: sublease
    label: 是否允许转租
    type: select
    required: true
    options:
      - value: 允许
        label: 允许
      - value: 禁止
        label: 禁止
    validate: {}
    visibleWhen: null
    sortNo: 140
    span: 1
  - key: breach_liability
    label: 违约责任
    type: textarea
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 150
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
    sortNo: 160
    span: 1
  - key: contract_date
    label: 签订日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 170
    span: 1
  - key: lessor_sign
    label: 出租人（签章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 180
    span: 1
  - key: lessee_sign
    label: 承租人（签章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 190
    span: 1
---

# 租赁合同

**出租人（甲方）：**{{lessor_name}}

**承租人（乙方）：**{{lessee_name}}

甲乙双方依据《中华人民共和国民法典》及相关法律规定，就乙方向甲方承租财产事宜，经协商一致订立本合同。

## 第一条 租赁物

租赁物坐落于 {{property_location}}，面积 {{property_area}} 平方米。租赁物状况：{{property_description}}。

## 第二条 租赁期限

租赁期限为 {{lease_term}}，自 {{lease_start}} 起至 {{lease_end}} 止。

[VERIFY:租赁期限不得超过二十年；超过部分无效。续租应在期满前依约提出并另行订立合同]

## 第三条 租金及押金

月租金人民币 {{monthly_rent}} 元，按 {{payment_cycle}} 支付。乙方应向甲方支付押金人民币 {{deposit}} 元，租赁期满且乙方结清费用、返还租赁物后无息退还。

## 第四条 租赁用途

乙方承诺租赁物仅用于 {{use_purpose}}，不得擅自改变用途或从事违法活动。

## 第五条 维修责任

{{maintenance}}

## 第六条 转租

本租赁物转租：{{sublease}}。未经甲方书面同意转租的，甲方有权解除合同。

## 第七条 违约责任

{{breach_liability}}

## 第八条 争议解决

因本合同发生的争议，双方应协商解决；协商不成的，按 {{dispute_resolution}} 方式处理。

本合同一式两份，甲乙双方各执一份，自 {{contract_date}} 起生效。

出租人（签章）：{{lessor_sign}}

承租人（签章）：{{lessee_sign}}

> 来源说明：本模板依据中国法律文书实践与现行法律规定独立编写，未复制任何第三方模板正文；法规以最新有效发布版本为准。
