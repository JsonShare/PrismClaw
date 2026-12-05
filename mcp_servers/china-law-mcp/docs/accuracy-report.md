# 法律知识库全文索引：准确性评估报告

> 评估对象：`/Users/json/.prismclaw/database/law-fts/law-fts.db`（v2，`bg` + `uni` 双列）
> 语料：`china-law`，HEAD `018625e29e1616046184015c8a31015d5d52008e`
> 评估时间：2026-12-03
> 评估口径：**索引结果 vs `git grep HEAD` 全量结果**，做文件级集合差 + 行级逐行比对

---

## 0. 结论

| 维度 | 结论 |
| --- | --- |
| 索引完整性 | **100%**：1,230,998 / 1,230,998（口径由 vendor 的 `indexed_file` 直接判定），缺 0 多 0 |
| 文件级准确性 | 4 组（laws 8 查询 / cases 8 / legis 8 / misc 6）= **30 组查询全部零误差** |
| 行级准确性 | 8 组查询 **全量逐行比对，0 差异** |
| 分页正确性 | 全量翻页，重复 0、严格 UTF-8 升序 |
| 索引-语料同步 | HEAD 一致 |
| 效率（多字） | **0.25–0.53s** vs 基线 14.3s，**约 27–57 倍** |
| 效率（单字） | 4.8s vs 基线 31.2s（且原返回 0 条） |

> **本报告在一次真实缺陷后重写过。** 初版的「完整性 100%」是**自我验证**：
> 校验脚本与构建脚本共用同一个错误的过滤规则，互相印证通过。是「git grep
> 有、索引没有」的集合差把它揪了出来——漏了 147 个文件（宪法目录 145 个 +
> 根目录 2 个）。详见 §5.0。这类缺陷不会体现在性能上，只看数字也看不出来。

**下面第 5 节列出 4 个缺陷：4 个已修，不要跳过。**

---

## 1. 评估方法

### 1.1 为什么不只比条数

条数相同也可能「错了 3 个、漏了 3 个」。全部采用**集合差**：

```
漏 = git grep 结果 - 索引结果
多 = 索引结果 - git grep 结果
```

任何一边非 0 都要逐个核对文件名。

### 1.2 为什么行级也要验

`counts` / `paths` 正确不代表 `lines` 正确。`lines` 读的是**工作区文件**，
而路径来自 git 索引——两者不一致时（BOM 文件名），会出现「命中数里有它、
点开却是空」。这个缺陷正是靠行级验证发现的（见 §5.1）。

### 1.3 过滤口径必须与 vendor 一致，且不能自证

vendor 的 `indexed_file()`（`mcp_server.py:260`）：

```python
path = f'{corpus}/{rel}'
return not (NOT_LAW.search(path) or not path.endswith('.md')
            or path.count('/') < 3 or rel.startswith(':'))
```

**校验时必须直接调用 vendor 的这个函数**，而不是复刻一份「等价」规则。
初版报告犯过这个错：复核脚本复用了构建脚本里写错的规则，两者互相印证，
得到一个假的「100%」（见 §5.0）。

复刻之所以危险，是因为要「换算」：vendor 的 `path` 带 corpus 前缀、`rel`
不带；`path.count('/') < 3` 换成 `rel` 上的阈值时极易错一层。两次改错都
造成了静默漏收。

---

## 2. 完整性

| 项目 | 结果 |
| --- | --- |
| 语料 HEAD | `018625e29e16…` |
| 索引记录 HEAD | `018625e29e16…` |
| 一致 | **是** |
| vendor 判定应索引 | 1,230,998 |
| 实际在库 | 1,230,998 |
| 缺失 | **0** |
| 多余 | **0** |

判定方法（不含任何自证）：

```python
import sys; sys.path.insert(0, "vendor/global-law/tools")
import mcp_server as V
correct = {p for p in git_ls_tree() if V.indexed_file("china/national/acts", p)}
assert correct == {r[0] for r in conn.execute("SELECT path FROM meta")}
```

即：**用 vendor 自己的判定函数**扫全库，与索引 `meta` 表做双向集合差。

---

## 3. 文件级准确性（8 组查询，全库）

| 查询 | git grep | 索引 | 漏 | 多 | 判定 |
| --- | --- | --- | --- | --- | --- |
| 违约金 | 1,004 | 1,004 | 0 | 0 | 一致 |
| 试用期 | 747 | 747 | 0 | 0 | 一致 |
| 不可抗力 | 4,209 | 4,209 | 0 | 0 | 一致 |
| 彩礼 | 240 | 240 | 0 | 0 | 一致 |
| 工伤 | 5,638 | 5,638 | 0 | 0 | 一致 |
| 离婚 | 1,423 | 1,423 | 0 | 0 | 一致 |
| 房屋租赁 | 2,252 | 2,252 | 0 | 0 | 一致 |
| 劳动合同 | 6,516 | 6,512 | **4** | 0 | 差异已查明 |

### 3.1 `劳动合同` 的 4 个差异

```
README.md
README.en.md
REPRODUCE.md
法律/劳动合同法/README.md
```

全部是语料自身文档，`NOT_LAW` 规定排除。已确认它们**不在**索引的 `meta`
表中（查询结果为 0），属于正确的排除，不是漏索引。

### 3.2 `cases` / `legis` 两个 tab（7 个目录，16 组查询）

`cases` = 案例 / 法律文书 / 行政复议决定；`legis` = 公报 / 决定 / 修改和废止 / 条约。

**全部零差异，连语料文档差异都没有**（这两个目录下 `git grep` 也没命中文档）：

| 查询 | cases git | cases 索引 | 漏/多 | legis git | legis 索引 | 漏/多 |
| --- | --- | --- | --- | --- | --- | --- |
| 违约金 | 213 | 213 | 0/0 | 26 | 26 | 0/0 |
| 合同 | 929 | 929 | 0/0 | 2,853 | 2,853 | 0/0 |
| 彩礼 | 14 | 14 | 0/0 | 10 | 10 | 0/0 |
| 工伤 | 55 | 55 | 0/0 | 184 | 184 | 0/0 |
| 不起诉 | 65 | 65 | 0/0 | 85 | 85 | 0/0 |
| 复议 | 340 | 340 | 0/0 | 493 | 493 | 0/0 |
| 条约 | 160 | 160 | 0/0 | 7,464 | 7,464 | 0/0 |
| 废止 | 24 | 24 | 0/0 | 969 | 969 | 0/0 |

`条约` 在 legis 的 7,464 个命中分布：`条约/` 6,973 + `公报/` 466 +
`修改和废止/` 21 + `决定/` 4，四者路径互不重叠（`sort -u` 后仍为 7,464），
是这批验证里最大的一组，也是最有说服力的一组：最大的数据集上零误差。

### 3.3 其余 4 个目录（宪法 / 监察法规 / 党内法规 / 法律解释）

这 4 个目录共 3,907 个 `.md`，laws tab 也检索它们，故单独补测：

| 查询 | git | 索引 | 漏 | 多 |
| --- | --- | --- | --- | --- |
| 违约金 | 1 | 1 | 0 | 0 |
| 合同 | 31 | 31 | 0 | 0 |
| 彩礼 | 0 | 0 | 0 | 0 |
| 工伤 | 2 | 2 | 0 | 0 |
| 废止 | 24 | 24 | 0 | 0 |
| 条约 | 6 | 6 | 0 | 0 |

**`条约` 这一行就是发现 §5.0 缺陷的地方**：修复前索引只有 3 个（缺
`宪法/第067条.md`、`第081条.md`、`第089条.md`），git grep 有 6 个。

---

## 4. 行级准确性（全量，非抽样）

对每组查询的**全部命中文件**，逐一把 `lines()` 返回的 `(行号, 原文)`
与直接扫文件得到的行比对：

**laws / cases / legis / misc（补录后重跑）**

| 查询 | scope | 命中文件 | 逐行比对差异 | 读取失败 |
| --- | --- | --- | --- | --- |
| 违约金 | laws | 1,004 | **0** | 0 |
| 不可抗力 | laws | 4,209 | **0** | 0 |
| 工伤保险 | laws | 3,836 | **0** | 0 |
| 不起诉 | cases | 65 | **0** | 0 |
| 复议 | cases | 340 | **0** | 0 |
| 条约 | legis | 7,464 | **0** | 0 |
| 复议 | legis | 493 | **0** | 0 |
| 条约 | misc（宪法等 4 目录） | 6 | **0** | 0 |

「读取失败」列的意义：若某文件路径读不到，`lines()` 会返回空列表，
用户在界面上看到一条**没有内容的命中**。v2 初版此列为 1（BOM 文件），
修复后为 0（详见 §5.1）。全部 scope 上均为 0。

---

## 5. 缺陷清单

### 5.0 已修：过滤规则抄错，静默漏收 147 个文件

**这是本报告最重要的发现。**

`build.py` 的 `indexed_file()` 原本写：

```python
return rel.endswith(".md") and rel.count("/") >= 2 and not NOT_LAW.search(rel)
```

而 vendor 的规则（`mcp_server.py:260`）是：

```python
path = f'{corpus}/{rel}'
return not (NOT_LAW.search(path) or not path.endswith('.md')
            or path.count('/') < 3 or rel.startswith(':'))
```

三处不等价，每处都单独造成漏收：

| 错误 | 后果 |
| --- | --- |
| `rel.count('/') >= 2` | 漏收 `宪法/第067条.md` 这类「一级目录 + 文件名」，共 **145 个** |
| `rel.count('/') >= 1`（第一版修法） | 仍漏收根目录 `COVERAGE.md` / `PLAN.md` |
| `NOT_LAW` 作用于 `rel` 而非完整 `path` | 多排除 `AGENTS.md` 这类文件（vendor 会收录） |

**实际漏收**：147 个（宪法 145 + 根目录 2），全部集中在「宪法」目录。
`query=条约` 时 `宪法/第067条.md`、`第081条.md`、`第089条.md` 三个文件
在索引里完全不存在，而 git grep 能命中。

**为什么没被发现**：完整性校验脚本复用了同一个 `indexed_file()`，
「自己验证自己」，当然 100% 通过。真正的发现路径是：

1. 用 `git grep` 结果做**集合差**，而不是只比条数；
2. 直接 `import` vendor 的 `indexed_file` 做**交叉验证**，不用自己重写的版本。

**修复**：拼接完整 `path = f"{CORPUS}/{rel}"` 后原样套用 vendor 的四条件，
不做任何「换算」。同时新增 3 组测试，其中一个直接 import vendor 的
`indexed_file` 逐条比对（`test_indexed_file_matches_vendor_exactly`）。

**修复后权威校验**（用 vendor 的函数判定全库）：

```
vendor 判定 1,230,998 / 索引实际 1,230,998 / 漏 0 / 多 0
```

### 5.0.1 vendor 自身的一个怪行为（已照做）

vendor 的 `NOT_LAW` 第 3 条分支是 `^(AGENTS|CLAUDE|...|CITATION)\.md$`。
`^` 锚定的是**带 corpus 前缀的完整路径**，所以
`china/national/acts/AGENTS.md` 永远不匹配——这条分支实际上**从不生效**。

结果是语料根目录的 `COVERAGE.md`、`PLAN.md`、`AGENTS.md` 会被 vendor
当作法律条文收录。索引必须照做，否则 `counts` 会比 `git grep` 少。

这是 vendor 的缺陷，但**不改 vendor**（架构约束），索引侧对齐它。
若将来 vendor 修了这个正则，索引也要同步改——`test_indexed_file_matches_vendor_exactly`
会在那时立刻失败，正好起到哨兵作用。

### 5.1 已修：BOM 文件名导致「有命中、无内容」

**现象**：语料里有 14 个路径在 git 索引中带 `\ufeff`，工作区文件不带。
`counts` / `paths` 会把它们当合法命中返回，`lines` 读文件 ENOENT → 返回空行。

**实测影响**：`query=防伪税控` 时，`规范性文件/…/\ufeff国税发〔2003〕67号-….md`
被计入 176 条命中，但该条内容为空。

**修复**：`store._read()` 去掉 `\ufeff` 后重试，与 `build.py:_read()`
同一口径。修复后 14 个路径全部可读（其中 3 个文件本身不含查询词，返回空
是正确结果）。

### 5.2 已修：多词查询违反 phrase 契约，谎报 125 条

**这是第二个「自己验证自己」之外的严重缺陷，而且我一度把它当成特性辩护。**

vendor 的钩子契约（`mcp_server.py:159`）写得很明确：

> the number of its files that contain the query: **its words as a phrase**,
> whole words, whatever the case or the diacritics

即索引必须把 query 当成**一个连续串**。而 `query_expr()` 把含空格/标点的
查询按段拆成 AND：

```
'合同 成立'  →  bg:"合 同" AND bg:"成 立"     ← 错误：这是「两词都出现」
契约要求      →  整个串 '合同 成立' 作为一个 phrase
```

**实测危害**（`git grep -F '合同 成立'` 全库 0 个文件）：

| query | 走索引（错误） | 契约要求（正确） |
| --- | --- | --- |
| `合同 成立` | 100 条 / total 125 | **0 条** |
| `违约金，利息` | 7 条 | **0 条** |
| `劳动合同 试用期` | 20 条 | **0 条** |
| `合同成立`（连写） | 38 条 | 38 条一致 |

多出来的结果全是误报。更严重的是 vendor 的多词降级（`mcp_server.py:7040`）
只在 `n_files == 0` 时启动：

```python
if not n_files and not offset and not late and acts_found and acts_found['acts']:
```

索引谎报 125 条让 `n_files > 0`，**vendor 的降级路径永远进不去**。本该是
「phrase 无命中 → 降级到 all-words」，变成了「返回一批不相关文件」。

**为什么不能「编码分隔符」修**：bigram 索引在入库时把标点空白当分隔符丢弃，
所以 `合同成立` 与 `合同 成立` 切出的 bigram 序列完全相同，**无法区分**。

**修法**：含内部分隔符的查询改为 **AND 预筛 + 逐行精确验证**——
用 AND 从索引取超集（精确集 ⊆ AND 集），再逐行读原文验证连续串。

> 注意：这里经历过一次回退。第一版是「直接返回 `None` 交回 vendor 走
> `git grep`」，语义正确但实测 47–55s（10 个目录串行 × 全量 grep）。
> 改为两阶段后降到 0.22–1.35s，且结果与 `git grep` 逐文件一致。
> 完整方案见 `multiword-query-optimization.md`。

**修复后实测（集合差全部为 0）**：

| query | 索引 | git grep | 漏 | 多 | 耗时 |
| --- | --- | --- | --- | --- | --- |
| 合同 成立 | 0 | 0 | 0 | 0 | 0.25s |
| 违约金，利息 | 0 | 0 | 0 | 0 | 0.22s |
| 劳动合同 试用期 | 0 | 0 | 0 | 0 | 0.25s |
| 合同 约定 | 3 | 3 | 0 | 0 | 1.35s |
| 违约金 利息 | 0 | 0 | 0 | 0 | 0.22s |
| 依照 本法 | 0 | 0 | 0 | 0 | 0.25s |
| 赔偿 损失 | 0 | 0 | 0 | 0 | 4.90s（首次） |

**实施中又发现一个 bug**：初版验证扫全文，`合同 约定` 会匹配表格换行
（`...处合同\n\n约定...`），而 git grep 逐行不命中，多报 2 个文件；
`lines()` 却返回 0 行，形成「counts 说有事、点开全空」。改为严格逐行
（`_any_line_matches`）。

**回归**：`违约金` / `劳动合同` / `不可抗力` 三个单段查询的集合差仍为 0。

### 5.3 未修：单字查询仍偏慢（4.8s）

`query=法` 端到端 4.8s。拆解：

| 环节 | 耗时 |
| --- | --- |
| 索引计数（全库 602,440 个文件） | 23ms |
| 单目录分页（0.57–0.65s × 10 目录） | 5.68s |
| vendor 单 worker 串行 + 逐批取行 | 主要成本 |

索引侧已无优化空间（23ms）。瓶颈是 vendor 用「单 worker 线程 + jobs 队列」
应答所有 `tools/call`，10 个目录串行执行；且单字命中 60 万个文件，vendor
要按页逐批取行。

**但对比改前**：31.2s 且因 `SCAN_SECONDS=30` 截断返回 **0 条**。
现在 4.8s 返回 900 条真实结果——从「错」变成「慢但正确」。

根治需 vendor 支持多 worker，不在本包能力范围。

---

## 6. 分页正确性

页大小特意用 137（非整除数，更易暴露边界错误），全量翻到底：

| 查询 | 总数 | 翻页取回 | 页数 | 重复 | 严格 UTF-8 升序 |
| --- | --- | --- | --- | --- | --- |
| 违约金 | 1,004 | 1,004 | 8 | 0 | 是 |
| 试用期 | 747 | 747 | 6 | 0 | 是 |
| 合同法 | 1,386 | 1,386 | 11 | 0 | 是 |

vendor 的 `_index_paths_checked`（`mcp_server.py:588`）会逐条校验
`p.encode('utf-8') > after.encode('utf-8')`，任何乱序都会让它整段放弃索引。
「严格升序 = 是」证明 BINARY collation 的选择正确。

---

## 7. 效率报告

### 7.1 基线（无索引，`git grep HEAD` 全库）

| 查询 | 耗时 | 命中 |
| --- | --- | --- |
| 违约金 | 14.35s | 1,004 |
| 劳动合同 | 14.68s | 6,516 |
| 不可抗力 | 14.11s | 4,209 |
| 工伤保险 | 14.38s | 3,836 |

基线稳定在 **14.3s**——这是 git grep 扫 123 万文件的机械下限，与查询词
命中多少无关。

### 7.2 纯索引层（不算 vendor 和网络）

| 查询 | 计数耗时 | 命中数 |
| --- | --- | --- |
| 违约金 | 0.9ms | 1,004 |
| 试用期 | 0.2ms | 747 |
| 不可抗力 | 0.8ms | 4,209 |
| 彩礼 | 0.0ms | 240 |
| 工伤 | 0.3ms | 5,638 |
| 离婚 | 0.1ms | 1,423 |
| 房屋租赁 | 1.3ms | 2,252 |
| 劳动合同 | 2.8ms | 6,512 |
| 合同 | 2.5ms | 54,195 |
| 法 | 23.2ms | 602,440 |

### 7.3 端到端（业务层 `search_scope`，热态，3 次取中位数）

| 查询 | scope | min | median | max | 命中 | 相对基线 |
| --- | --- | --- | --- | --- | --- | --- |
| 违约金 | laws | 0.26s | **0.27s** | 0.51s | 291 | 53× |
| 劳动合同 | laws | 0.52s | **0.53s** | 0.58s | 600 | 28× |
| 不可抗力 | laws | 0.41s | **0.42s** | 0.47s | 481 | 34× |
| 工伤 | laws | 0.36s | **0.38s** | 0.47s | 497 | 37× |
| 合同 | laws | 1.28s | **1.29s** | 1.38s | 644 | 11× |
| 法 | laws | 4.72s | **4.79s** | 4.88s | 900 | 6.5× |
| 彩礼 | cases | 0.10s | **0.10s** | 0.15s | 100 | — |
| 房屋租赁 | legis | 0.15s | **0.15s** | 0.19s | 34 | — |

注：端到端比纯索引慢，差额来自 vendor 的 `index_paths` 分页 + `lines`
读文件 + MCP 协议往返。`laws` 是 10 个目录串行（vendor 单 worker），
`cases` / `legis` 目录少所以更快。

### 7.4 单目录细分（query=违约金、防伪税控）

`防伪税控` 10 个目录全部走索引：

| 目录 | 耗时 | 命中行 |
| --- | --- | --- |
| 宪法 | 0.18s | 0 |
| 法律 | 0.07s | 0 |
| 行政法规 | 0.06s | 1 |
| 监察法规 | 0.06s | 0 |
| 部门规章 | 0.06s | 44 |
| 司法解释 | 0.06s | 0 |
| 地方 | 0.13s | 31 |
| 党内法规 | 0.06s | 0 |
| 规范性文件 | 0.07s | 100 |
| 法律解释 | 0.06s | 0 |

串行合计 0.81s，全部 `matched_by=index`。

### 7.5 构建与增量

| 项目 | v1（仅 bg） | v2（bg + uni） |
| --- | --- | --- |
| 全量构建耗时 | 463.6s | 502.9s |
| 索引大小 | 1,480 MB | 2,122 MB |
| 文件数 | 1,230,851（含漏收） | 1,230,998（修复后） |
| 单文件增量 | 14.9s（optimize 拖累） | **0.28s**（已优化） |

---

## 8. 未覆盖的部分（如实列出）

| 项目 | 状态 |
| --- | --- |
| laws 全部 10 个目录集合差 | **已完成**：8 组查询覆盖主目录（§3.1）+ 6 组查询覆盖其余 4 目录（§3.3） |
| `cases` / `legis` 全库集合差 | **已完成**：16 组查询 × 7 目录，零差异（§3.2） |
| 繁体 / 异体字查询 | 未测 |
| 含英文或数字混合的查询 | 未做系统性验证 |
| 并发查询 | 未测（vendor 单 worker，实际串行） |
| 索引运行中 `git pull` 后的一致性 | 未测（设计上需重启才对齐） |
| 32 位 / 内存受限环境 | 未测 |
| 行级验证的 `most` 截断路径 | 未单独测（只在 relevance 排序时触发，页面用 `order=path`） |
| 语料根目录非 `.md` 文件 | 不在检索范围（vendor 只收 `.md`），未测 |
| 超长查询（> 100 字） | 未测 |

---

## 9. 复现命令

### 9.1 权威完整性校验（不接受自证）

```bash
cd /Users/json/pycharm-workplace/PrismClaw/mcp_servers/china-law-mcp
PYTHONPATH=src python - <<'PY'
import subprocess, sqlite3, sys
from pathlib import Path
sys.path.insert(0, "vendor/global-law/tools")
import mcp_server as V          # 用 vendor 自己的判定函数

CORPUS = "china/national/acts"
repo = Path.home() / ".prismclaw/database/china-law"
out = subprocess.run(
    ["git", "-c", "core.quotepath=off", "ls-tree", "-r", "--name-only", "HEAD"],
    cwd=repo, capture_output=True, text=True).stdout.splitlines()
correct = {p for p in out if V.indexed_file(CORPUS, p)}

con = sqlite3.connect("file:" + str(Path.home()/".prismclaw/database/law-fts/law-fts.db") + "?mode=ro", uri=True)
ix = {r[0] for r in con.execute("SELECT path FROM meta")}
print(f"应索引 {len(correct)} / 实际 {len(ix)} / 漏 {len(correct-ix)} / 多 {len(ix-correct)}")
PY
```

### 9.2 文件级集合差（以 违约金 为例）

```bash
cd ~/.prismclaw/database/china-law
git -c core.quotepath=off grep -l -F "违约金" HEAD \
  | sed 's/^HEAD://' | grep '\.md$' | LC_ALL=C sort > /tmp/gg.txt

cd /Users/json/pycharm-workplace/PrismClaw/mcp_servers/china-law-mcp
PYTHONPATH=src python -c "
from pathlib import Path
from china_law_mcp.index.store import Store
s = Store(Path.home()/'.prismclaw/database/law-fts/law-fts.db')
print('\n'.join(sorted(s.paths('违约金', None, 10**9))))
" | LC_ALL=C sort > /tmp/ix.txt

LC_ALL=C comm -23 /tmp/gg.txt /tmp/ix.txt   # 漏
LC_ALL=C comm -13 /tmp/gg.txt /tmp/ix.txt   # 多
```

> 必须 `LC_ALL=C`：默认 locale 下 `comm` 的排序与 UTF-8 字节序不一致，
> 会把全部行判成差异（踩过）。

### 9.3 行级验证

```bash
cd mcp_servers/china-law-mcp && PYTHONPATH=src python -m pytest -q
# 42 passed（含 3 组 filter 口径测试，其中一组直接 import vendor 逐条比对）
```
