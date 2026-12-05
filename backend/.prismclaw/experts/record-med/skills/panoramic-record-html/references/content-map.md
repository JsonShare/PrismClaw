# 模板槽位表

模板是一份可直接运行的单文件页面。下表按视图列出要替换的位置、选择器与字段口径。替换时保留标签、class、id 与 `data-*`，只改文本与数据。

## 0 · 文档头

| 位置 | 选择器 | 内容 |
|---|---|---|
| 标题 | `<title>` | `全景病历 · <姓名或代号> · <科室>` |
| 语言 | `<html lang>` | `zh-CN` |
| 主题 | `<html data-theme>` | 默认 `light`；脚本读 `localStorage['prismclaw-theme']` |
| 页脚 | `footer.foot` | 居中一句统一说明：`本内容基于 <N> 份数据整理而成，时间范围为 <起> 至 <止>；内容由 AI 生成，请仔细甄别。`。N = 检验项数 + 影像次数，起止 = 页面最早与最晚事件。页面上不再出现数据源、记录数、生成时间等元信息行 |

### 导航计数 `.tablist`

两个 Tab 各带一个 `<span class="c">N</span>`：全病程时间轴 = `.tl-row` 条数、指标趋势 = `SERIES` 项数。这两处最容易漏改——页面里看不出问题，但导航空口说「9」而列表只有 7 条时，读的人会怀疑整页数据。

## 1 · 患者抬头 `.hero`

| 字段 | 选择器 | 说明 |
|---|---|---|
| 姓名/代号 | `.p-name` | 每页 1 处，字号 18px；匿名病例用「患者 A」这类代号 |
| 性别年龄 | `.p-meta` | `男 · 62 岁` |
| 状态标签 | `.tags .tag` | 高危/过敏/争议等；颜色只用 danger/warn/brand/ok/path/img 既有类。`.tags` 是 `.idline` 之后的独立一行，紧贴姓名行下方，不浮到右上角 |
| 主诊断标签 | `.dx-k` | 固定「主诊断」 |
| 主诊断 | `.dx-name` | 20px，全页最大字号，只有这一处 |
| 分期 | `.dx-line > span:first-child` | 如 `cT4N3M1c · Ⅳ 期`；原文写法照抄。**原文两处说法不一致时并列写在同一个 span 里**（如 `cT4N3M1c Ⅳ 期（病程记录另记 IIIc 期）`），并在风险卡点出冲突，不要只留一个 |
| 治疗线与进度 | `.cycle` | 文本 + `.segs` 四个 `<i>`，已完成的加 `class="on"`；末尾 `1/4` 同步 |
| 一句话现状 | `.dx-sum` | 出院/在院状态、当前治疗阶段 |
| 操作区 | 无 | 页头不放假按钮与数据截止：导入病历、生成 MDT 摘要、主题切换、「数据截至」一律不放；时间口径写在文书元信息与时间轴条目里 |

### 1.1 人体图与病灶标注 `.figure-card`

在 `.hero` 之后、风险卡之前，是整页唯一的解剖示意图块。

| 部分 | 选择器 | 说明 |
|---|---|---|
| 性别 | `.figure-card[data-sex]` | `male` / `female`，必须与患者性别一致；图片按性别+主题四选一显示，其余隐藏 |
| 图片 | `.bmap--male/.bmap--female` × `.bmap--light/.bmap--dark` | 模板已内联四张（男性 380×998、女性 380×1021），不要改尺寸比例 |
| 针点 | `.pin` | 内联 `--x` / `--y` 百分比（相对图片框），取器官中心；点用 `--accent` 实心 |
| 名称 | `.pin-lb` | 贴在点旁的病灶名称气泡：白底、1px 橙边、12px 圆角、橙红字 13px；≤40 字，多行用 `<br>`；默认右出，`data-side="left"` 左出 |
| 计数 | `figure` 的 `aria-label` | 「人体病灶示意图 · 共 N 处 · 示意图不替代影像报告」，N 与针点数一致；**图下不放任何可见文字** |

针点写法：

```html
<span class="pin" data-organ="stomach" style="--x:57%;--y:32.6%;--lb:16px">
  <span class="pin-dot" aria-hidden="true"></span>
  <span class="pin-lb">胃窦腺癌</span>
</span>
```

器官锚点：31 个器官的坐标、别名与默认标签方位都维护在 `assets/organ-anchors.json`（坐标已按现有男女两张图逐点复核：脑、小脑、甲状腺、乳腺、结肠、子宫、胆囊等位置在复核中修正过）。**不要手算百分比**，用脚本：

```bash
python3 "<技能目录>/scripts/place_pins.py" --list                    # 查 key 与坐标
python3 "<技能目录>/scripts/place_pins.py" --list --sex female
python3 "<技能目录>/scripts/place_pins.py" --file "$PRISMCLAW_OUTBOX_DIR/全景病历-XXX.html" --sex female \
    --pin 胃:胃窦腺癌 --pin 肝右叶:"肝右叶转移<br>42×31 mm"
```

`--pin` 接受 key（`stomach`）、中文名（`胃`）或别名（`胃窦`、`肝右叶`）；脚本会写 `data-organ`、取锚点坐标、生成 `.pin-lb` 名称气泡，并把 `figure` 的 `aria-label` 里「共 N 处」改成实际条数；旧页面残留的图例与说明会被清掉。锚点里没有的部位写 `data-organ="custom"` 并自定坐标，校验器只查范围不再对锚点。

常用 key：`brain` 脑、`cerebellum` 小脑、`thyroid` 甲状腺、`lymph_neck` 颈部淋巴结、`lung_r`/`lung_l` 左右肺、`hilum` 肺门、`pleura_r`/`pleura_l` 胸膜、`heart` 心脏、`liver` 肝、`gallbladder` 胆囊、`stomach` 胃、`spleen` 脾、`pancreas` 胰腺、`kidney_r`/`kidney_l` 肾、`colon_asc`/`colon_trans`/`colon_desc` 结肠、`rectum` 直肠、`bladder` 膀胱、`prostate` 前列腺、`uterus` 子宫、`ovary_r`/`ovary_l` 卵巢、`breast_r`/`breast_l` 乳腺、`bone_pelvis` 骨盆、`spine` 脊柱。

标注不超过 4 处；多于 4 处合并同器官（如「右肺下叶 + 纵隔淋巴结」）。

布局口径：健康概览 `.split` 是两列——左列人体图卡 440px、右列三张风险卡；≤1024 回单列。图宽 220px（≤680 时 200px），名称气泡贴在点旁，模板的 `fitPins()` 会按卡片实际盒子把气泡收回边界内，因此窄列也能显示名称，不需要图例兜底。

## 2 · 健康概览 `#view-overview`

### 2.1 人体示意图 `.figure-card`

- 图：`.bmap` 的 `src` 是内联 `data:image/png`，按 `data-sex` × 主题四选一。
- 名称与计数按 1.1 节口径：气泡 `.pin-lb` 贴在图上，图下不放任何文字。
- 非胸部病例：删除整个 `.figure-card`，把 `.split` 的 `grid-template-columns` 改成 `minmax(0,1fr)`（模板没有 `split--single` 这个类）。

### 2.2 风险卡 `.risk`（3 张）

| 字段 | 选择器 | 说明 |
|---|---|---|
| 序号 | `.risk-no` | `01` `02` `03`，按严重度排序 |
| 等级 | `.risk-tag` + `.risk.d/.w/.o` | `d`=关注（红）、`w`=重点（琥珀）、`o`=观察（蓝） |
| 依据条数 | `.risk-cnt` | 与 `.evi li` 数量一致 |
| 标题 | `.risk-t` | 一句判断，不超过 24 字 |
| 现状 | `.risk-facts dd`（第 1 行） | 原文事实，含时间与数值 |
| 判断 | `.risk-facts dd`（第 2 行） | 由现状推出的结论，不夸大 |
| 依据 | `.evi li` | 关键词片，6px 圆角 |

### 2.3 指标卡 `.metric`（8 张，可增减）

| 字段 | 选择器 | 说明 |
|---|---|---|
| 名称 | `.m-name` | 指标全名；英文缩写放括号里 |
| 来源 | `.m-src` | 影像 / 检验 / 病理 |
| 主值 | `.m-val .v` | 只写数字；异常加 `class="v w"`，关键进展加 `class="v d"` |
| 单位 | `.m-val .u` | `mm`、`ng/mL`、`×10⁹/L`、`%` |
| 变化 | `.m-sub` | 「较基线 +12 mm」「10-04 已降至 6.80」；无则整行删除 |
| 卡底左 | `.m-foot span:first-child` | 参考区间或基线日期 |
| 卡底右 | `.m-foot span:last-child` | 报告日期 |

指标卡是 3 列网格（≤1024 两列）。数量不必固定 8 张，但每张只放一个指标，不要把两个数值塞进一张卡。

### 2.4 综合解读 `.read-panel`

- 5 条 `.rd`，每条：`.rd-k`（类别：影像/肿瘤标志物/感染/血液学/待确认）+ `.rd-v`（正文）。
- 正文里要强调的数值用 `<strong>`，会自动套 `--accent-text`。
- 每条都要能在原文里找到对应句子；「待确认」这条写资料缺口与矛盾，不要写推测。

### 2.5 当前用药 `.mgroups`

- 组：`.medcard` + `.medcard-h h4`（组名）+ `.n`（药数）。
- 行：`.medrow` → 左列 `.med-name`（药名 + `.tag ok/warn`）+ `.med-sub`（起止与效果）；右列 `.med-data` 三行（剂量 / 频次 / 途径），右对齐。
- 说明：`.med-note`（灰底一行，写实际执行差异）。
- 组末提醒：`.med-warn`（米色块 + 标题 + `ul li`），写联合用药、叠加风险。

`.mgroups` 与 `.med-warn` 是**同级的两个兄弟块**，不是包含关系，两者之间由 `.med-warn` 的 `margin-top:var(--s4)` 留出 16px 空隙（与组卡之间同一档），不要删掉——替换用药组别时两个都要换，否则页面上会留下别人的联合用药提醒；没有用药时两块一起删，不要留空壳。

### 2.6 时间轴预览

- 只放最近 4 条；区块标题不写计数（页面上不出现「最近 4 条 / 共 N 条」），`查看全部` 跳到时间轴视图。
- 行结构：`.tl-date`（`em` 日期 + `span` 星期）、`.tl-dot i`（节点）、`.tl-t`（标题 + `.tag` 类型）、`.tl-d`（一句话）、`.tl-e li`（关联文书片）。

## 3 · 全病程时间轴 `#view-timeline`

- 头部不放「N 条记录 · <起> 至今」，也不写数据来源系统；记录数只体现在 Tab 计数里。
- 筛选 `#tlFilter`：`.fchip` 的 `data-t` 只能是 `all/诊疗/影像/检验/用药/病理`，计数用 `<span class="c">(N)</span>`，与行数一致。
- 行 `.tl-row`：按时间倒序；当前事件加 `cur`（实心节点）；连续同一天的第二条起加 `same`（隐藏重复日期）。
- `data-t` 决定筛选命中，必须与标题旁 `.tag` 的类型一致。

## 4 · 指标趋势 `#view-trend`

- 图表由脚本绘制，数据在 `var SERIES = [` 数组里，每项：
  - `t` 指标名、`sub` 中文名、`u` 单位、`ref:[下限,上限]`、`refLabel` 参考文案、`last` 最新值、`pts:[['MM-DD',值], ...]`
  - 只有 1 个时间点的指标不要放进来；`wide:true` 表示独占整行。
- 标题行只保留「色带为参考范围」这条图例说明，不写「N 项 · M 个时间点」。
- 趋势判读 `#h-tr`：3 条 `.rd`，按「肿瘤负荷 / 炎症 / 骨髓抑制」或病例实际维度写，每条给方向与下一步，不要下疗效结论。
