---
template_code: nda
name: 保密协议（NDA）
category: contract
mode: traditional
dispute_type: 保密协议
court_level: null
version: "1"
legal_basis:
  - ref: 中华人民共和国民法典
    effective_from: 2021-01-01
    expires_at: null
  - ref: 中华人民共和国反不正当竞争法
    effective_from: 2019-04-23
    expires_at: null
review_by: 2027-01-01
owner: contract-law
instruction: 生成保密协议时按本模板结构收集披露方与接收方、保密目的、保密信息范围、例外、义务、期限与违约责任。
fields:
  - key: party_a
    label: 披露方（甲方）姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 10
    span: 1
  - key: party_b
    label: 接收方（乙方）姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 20
    span: 1
  - key: purpose
    label: 保密信息披露目的
    type: textarea
    required: true
    placeholder: 如为评估双方合作可能性之目的
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 30
    span: 2
  - key: confidential_scope
    label: 保密信息范围
    type: textarea
    required: true
    placeholder: 列明技术信息、经营信息、客户资料等具体类别
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 40
    span: 2
  - key: exclusions
    label: 保密信息例外情形
    type: textarea
    required: false
    placeholder: 如已公开、独立开发、合法从第三方取得的信息
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 50
    span: 2
  - key: duty
    label: 保密义务
    type: textarea
    required: true
    placeholder: 约定使用范围、知悉人员限制与保护措施
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 60
    span: 2
  - key: term
    label: 保密期限
    type: text
    required: true
    placeholder: 如自本协议生效之日起三年
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 70
    span: 1
  - key: return_material
    label: 资料返还/销毁
    type: textarea
    required: false
    placeholder: 约定合作终止后资料的返还或销毁方式
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 80
    span: 2
  - key: breach_liability
    label: 违约责任
    type: textarea
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 90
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
    sortNo: 100
    span: 1
  - key: effective_date
    label: 生效日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 110
    span: 1
  - key: party_a_sign
    label: 披露方（签章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 120
    span: 1
  - key: party_b_sign
    label: 接收方（签章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 130
    span: 1
---

# 保密协议（NDA）

**披露方（甲方）：**{{party_a}}

**接收方（乙方）：**{{party_b}}

甲乙双方因 {{purpose}}，甲方将向乙方披露特定保密信息。为保护甲方合法权益，双方依据《中华人民共和国民法典》《中华人民共和国反不正当竞争法》等法律规定，经协商一致订立本协议。

## 第一条 保密信息

本协议所称保密信息指 {{confidential_scope}}。

## 第二条 例外情形

以下信息不属于保密信息：{{exclusions}}

[VERIFY:例外情形须由主张方举证；公开信息须在披露时已非保密状态]

## 第三条 保密义务

{{duty}}

## 第四条 保密期限

保密期限为 {{term}}。保密义务不因双方合作关系终止而免除，直至相关信息合法进入公有领域。

## 第五条 资料返还与销毁

{{return_material}}

## 第六条 违约责任

{{breach_liability}}

[VERIFY:违约金与损失赔偿的约定须合理；构成侵犯商业秘密的，可另行主张停止侵害与赔偿]

## 第七条 争议解决

因本协议发生的争议，双方应协商解决；协商不成的，按 {{dispute_resolution}} 方式处理。

本协议自 {{effective_date}} 起生效，一式两份，双方各执一份。

披露方（签章）：{{party_a_sign}}

接收方（签章）：{{party_b_sign}}

> 来源说明：本模板依据中国法律文书实践与现行法律规定独立编写，未复制任何第三方模板正文；法规以最新有效发布版本为准。
