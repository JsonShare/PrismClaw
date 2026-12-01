---
template_code: service-contract
name: 服务合同
category: contract
mode: traditional
dispute_type: 服务合同
court_level: null
version: "1"
legal_basis:
  - ref: 中华人民共和国民法典
    effective_from: 2021-01-01
    expires_at: null
review_by: 2027-01-01
owner: contract-law
instruction: 生成服务合同时按本模板结构收集委托方与服务方、服务范围、期限、费用、验收标准与成果归属。
fields:
  - key: client_name
    label: 委托方（甲方）姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 10
    span: 1
  - key: provider_name
    label: 服务方（乙方）姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 20
    span: 1
  - key: service_name
    label: 服务名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 30
    span: 1
  - key: service_scope
    label: 服务内容与范围
    type: textarea
    required: true
    placeholder: 逐项列明服务事项、交付物、服务方式与服务边界
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 40
    span: 2
  - key: service_period
    label: 服务期限
    type: text
    required: true
    placeholder: 如自×年×月×日至×年×月×日
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 50
    span: 1
  - key: service_fee
    label: 服务费用（元）
    type: number
    required: true
    options: []
    validate:
      min: 0
      message: 费用应为非负数
    visibleWhen: null
    sortNo: 60
    span: 1
  - key: payment_terms
    label: 付款条件
    type: textarea
    required: true
    placeholder: 列明付款节点、比例、发票要求与付款期限
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 70
    span: 2
  - key: acceptance_standard
    label: 服务验收标准
    type: textarea
    required: false
    placeholder: 列明验收指标、验收期限与不合格的处理方式
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 80
    span: 2
  - key: confidentiality
    label: 保密条款
    type: textarea
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 90
    span: 2
  - key: ip_ownership
    label: 知识产权归属
    type: textarea
    required: false
    placeholder: 明确服务成果著作权、专利及其他权利的归属与使用范围
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 100
    span: 2
  - key: breach_liability
    label: 违约责任
    type: textarea
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 110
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
    sortNo: 120
    span: 1
  - key: contract_date
    label: 签订日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 130
    span: 1
  - key: client_sign
    label: 委托方（签章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 140
    span: 1
  - key: provider_sign
    label: 服务方（签章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 150
    span: 1
---

# 服务合同

**委托方（甲方）：**{{client_name}}

**服务方（乙方）：**{{provider_name}}

甲乙双方依据《中华人民共和国民法典》及相关法律规定，就乙方向甲方提供 {{service_name}} 事宜，经协商一致订立本合同。

## 第一条 服务内容与范围

{{service_scope}}

## 第二条 服务期限

服务期限为 {{service_period}}。乙方应按约定进度提供服务；需变更服务计划的，应经甲方书面同意。

## 第三条 服务费用及付款

服务费用合计人民币 {{service_fee}} 元。付款条件：{{payment_terms}}。

## 第四条 验收

{{acceptance_standard}}

[VERIFY:验收标准应可量化、可执行，避免以"甲方满意"等主观标准作为唯一依据]

## 第五条 保密

{{confidentiality}}

## 第六条 知识产权归属

{{ip_ownership}}

## 第七条 违约责任

{{breach_liability}}

## 第八条 争议解决

因本合同发生的争议，双方应协商解决；协商不成的，按 {{dispute_resolution}} 方式处理。

本合同一式两份，甲乙双方各执一份，自 {{contract_date}} 起生效。

委托方（签章）：{{client_sign}}

服务方（签章）：{{provider_sign}}

> 来源说明：本模板依据中国法律文书实践与现行法律规定独立编写，未复制任何第三方模板正文；法规以最新有效发布版本为准。
