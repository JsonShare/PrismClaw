# 法律语料全文索引

`china-law-mcp` 的 `search_law` 默认走 vendor 的全量 `git grep`：在 123 万个
`.md` 上跑一次要 15–28 秒。本包给 vendor 的 `search_index` 钩子补一份 SQLite
FTS5 索引，把同一次检索降到 0.1–0.5 秒。

索引是**加速手段，不是检索的前置条件**。索引缺失、损坏、版本不符，钩子一律
返回 `None`，vendor 自动退回 `git grep`——慢，但结果仍然正确。

---

## 1. 为什么需要自己实现

vendor `mcp_server.py:210` 只定义了钩子契约：

```python
search_index = None
```

官方托管服务（`global-law.lexifina.com`）实现了它，但**没有开源**。证据是它
的响应带 `matched_by=index` 与 `page.total=null + total_at_least`，而本地
vendor 永远给 `matched_by=None` 与精确总数。

钩子契约（`mcp_server.py:153-204`）的核心三个方法：

| 方法 | 用途 |
| --- | --- |
| `counts(query, corpora, case_law)` | 每个语料有多少文件含查询词 |
| `paths(query, corpus, after, size)` | 该语料含查询词的文件路径，UTF-8 字节升序分页 |
| `lines(query, corpus, rev, names, most)` | 给定候选文件，直接返回命中行（省掉 git grep） |

其余（`ranked` / `candidates` / `paths_many` / `top_files` / `acts`）都是可选，
缺失时 vendor 用 `getattr(hook, ..., None)` 探测并降级。

---

## 2. 索引位置（硬约束）

**必须与语料同级**：

```
~/.prismclaw/database/
├── china-law/          # 语料（git 仓库）
└── law-fts/
    └── law-fts.db      # 索引
```

路径由 `acts_root.parent / "law-fts"` 推导，不硬编码——`CLM_ACTS_ROOT` 改了，
索引位置自动跟随。

三个理由：

1. `database/` 本身**不是 git 仓库**，索引放这里不会污染语料仓库的
   `git status`
2. 不放 `china-law/.git/global-law-cache/`：vendor 对该目录有清理逻辑
   （`law.py:5307`），会误删
3. 与语料同盘，构建时不会跨盘拷贝

---

## 3. 索引结构

```sql
CREATE TABLE meta (id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE);
CREATE VIRTUAL TABLE fts USING fts5(
    bg,                    -- 中文 bigram
    uni,                   -- 单字（去重）
    content='',            -- contentless：不存正文
    contentless_delete=1,  -- 允许 DELETE（增量更新必需）
    tokenize='unicode61'
);
CREATE TABLE state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
```

### 3.1 为什么是「FTS5 + 普通表」

`content=''` 的 contentless 表**取不回任何列值**（实测 `SELECT path` 返回
`None`）。所以 `path` 必须放普通表 `meta` 里，用 `rowid` 与 FTS5 表关联。

### 3.2 为什么 path 用 BINARY collation

vendor 的 `_index_paths_checked`（`mcp_server.py:588`）逐条校验
`p.encode('utf-8') > after.encode('utf-8')`。SQLite 默认的 BINARY collation
与 UTF-8 字节序一致（已实测验证），所以 `ORDER BY path` 直接满足契约。

**不能用 `COLLATE NOCASE`**，那会破坏字节序，vendor 会判定「路径乱序」并整段
放弃索引。

### 3.3 为什么不用 FTS5 的 trigram 分词器

trigram 对 **2 字查询返回 0 条**（实测 `'合同' -> 0 个文件`），而中文两字词是
最高频的查询形式。只能自己做 bigram。

### 3.4 中文切分规则

见 `tokenizer.py`，三条规则都是实测踩出来的：

**规则 1：标点必须分段。** 早期版本先抹掉标点再切 bigram，把「合同，成立」
拼成跨标点的 `同成`，导致「合同」误召回 8 个文件。按标点切段、段内独立切分
后误召归零（20,000 个真实文件上 9 组查询误 0 漏 0）。

**规则 2：查询与入库必须用同一套切分。** 入库切 bigram，查询也切 bigram，
再用 FTS5 的 phrase 语法（`bg:"违约 约金"`）要求 token 位置连续，等价于原文
连续出现「违约金」。用单纯 AND 会退化成超集（误召回）。

**规则 3：单字单独一列。** bigram 表达不了「法」这种单字查询。早期只能返回
`None` 让 vendor 退回全量 grep——实测 31 秒，且因 vendor 的 `SCAN_SECONDS=30`
直接返回 0 条，看起来像「查无此词」，实际是超时。

### 3.5 unigram 列的代价

20,000 个真实条文上的抽样估算为 +28%，但**全量实测是 +43%**：

| 布局 | 全量实测 | 每文件 |
| --- | --- | --- |
| 只有 `bg` | 1,480 MB | 1.23 KB |
| `bg` + `uni` | 2,122 MB | 1.76 KB |

抽样低估的原因是短文件占比：20,000 个样本里长条文偏多，去重收益被高估。
全量里大量「一句话条文」，`uni` 相对 `bg` 的增量更接近 1:1。

换来的是单字查询从「31 秒且常超时返回 0」变成 0.6s 计数 / 单目录 0.6s 分页。

`uni` 存的是**去重后的字集合**（不是全文 unigram 串），所以高频字
（「的」出现在 93% 的文件里）不会让索引爆炸——这是 43% 而非数倍的原因。

---

## 4. 查询表达能力

vendor 的钩子契约（`mcp_server.py:159`）要求索引把 query 当作**一个 phrase**：

> the number of its files that contain the query: **its words as a phrase**,
> whole words, whatever the case or the diacritics

| 查询形态 | 索引表达式 | 说明 |
| --- | --- | --- |
| 单字「法」 | `uni:"法"` | unigram 列 |
| 两字「合同」 | `bg:"合 同"` | 单 bigram，phrase |
| 三字「违约金」 | `bg:"违 约 约金"` | phrase，要求位置连续 |
| 连写「合同成立」 | `bg:"合 同 同成 成立"` | phrase |
| 含空格「合同 成立」 | AND 预筛 + 精确验证 | 见 §4.1 |
| 含标点「违约金，利息」 | AND 预筛 + 精确验证 | 见 §4.1 |
| 含引号/破折号变体 | **`None`** → git grep | 见 §4.2 |
| 全空白 | `None` | 调用方拒绝（API 层已拦） |

### 4.1 含分隔符查询：AND 预筛 + 精确验证

bigram 索引在入库时把标点和空白当分隔符丢弃（`_SEG`），所以：

```
原文「合同成立」  → bigram 序列 = 合同 同成 成立
原文「合同 成立」 → bigram 序列 = 合同 同成 成立   ← 完全相同
```

**bigram 层面无法区分**。但有一个关键性质：

```
精确集（含连续串） ⊆ AND 集（各词都出现）
```

所以分两阶段：

1. **AND 预筛**：`bg:"合同" AND bg:"成立"` 取候选（毫秒级）
2. **精确验证**：逐行读候选文件，正则匹配连续串（3,645 文件/秒）

阶段 2 直接读原文，**结果与 `git grep` 逐文件一致**，不是近似。

实测（全库 1,230,998 文件）：

| query | AND 候选 | 精确 | 耗时（原） |
| --- | --- | --- | --- |
| 合同 成立 | 6,918 | 0 | 0.25s（55s） |
| 违约金，利息 | 331 | 0 | 0.22s（47s） |
| 劳动合同 试用期 | 279 | 0 | 0.25s（~50s） |

**必须逐行验证**：初版扫全文，`合同 约定` 会匹配表格换行
（`...处合同\n\n约定...`），而 git grep 逐行不命中——实测多报 2 个文件，
且 `lines()` 对这些文件返回 0 行（自相矛盾）。见 `_any_line_matches()`。

**验证结果缓存**：vendor 一次查询会连调 `counts` → `paths` → `lines`，
三者候选集相同。`_phrase_cache`（LRU 8）让全量验证只跑一遍。

### 4.2 为什么含排版变体时交回 vendor

vendor 的 `loose_pattern` 会把引号、破折号展开成多种排版变体
（`VARIANTS`：`"` 匹配 `"` `"` `„`，`—` 匹配六种破折号），罗马尼亚字母
还会展开变音符（`LETTER_FORMS`）。中文语料里这些几乎不出现，但一旦出现
就会漏匹配。故含这些字符时返回 `None`，**宁慢不错**。

---

## 5. 子目录检索的特殊处理

### 5.1 vendor 的硬门槛

`mcp_server.py:6922`：

```python
able = [c for c, _ in pins if scoped(c, scope) == '' and not placed_elsewhere(c)]
```

**只有 `scope` 正好是 corpus 根时，索引才会被调用。** 传
`china/national/acts/地方` 这种子目录，`scoped()` 返回非空，`able` 为空，
索引完全不参与——退回全量 grep（实测「地方」单目录 16 秒）。

而 `manifest.json` 里 china 只有 **1 个 corpus**（`china/national/acts`），
`地方`/`法律`/`行政法规` 都是它内部的子文件夹。业务层按 tab 分目录检索时，
10 个请求全部绕过索引。

### 5.2 解法：包装索引函数，不改 `scoped`

`official.py:_mount_search_index` 做三件事：

1. **包装 `scope_arg`**：把当前请求的 scope 记到 `mcp_server._call.scope`
2. **包装 `index_counts` / `index_paths` / `index_lines`**：当 scope 是本
   corpus 的子目录时，索引函数自己补上 corpus（vendor 传的是空列表）
3. **`LawIndex.set_scope()`**：把 scope 转成 `path LIKE '地方/%'` 过滤条件

**为什么不改 `scoped` 本身**：它还被 `within()`（决定 grep 范围）等 20 处
调用，改了会破坏 grep 逻辑。包装索引函数是影响面最小的做法。

实测（query=违约金，热态）：

| 目录 | 索引前 | 索引后 |
| --- | --- | --- |
| 地方 | 16.0s | 0.09s |
| 法律 | 0.38s | 0.09s |
| 案例 | 0.36s | 0.13s |
| 公报 | 1.20s | 0.13s |

---

## 6. 构建与增量

### 6.1 CLI

```bash
cd mcp_servers/china-law-mcp

python -m china_law_mcp.index.build --rebuild   # 全量重建（约 8 分钟）
python -m china_law_mcp.index.build             # 增量（按 git diff）
python -m china_law_mcp.index.build --ensure    # 启动对齐（缺失只报告）
python -m china_law_mcp.index.build --stats     # 只看状态
```

`make mcp-law-index` 是等价入口。

### 6.2 三种模式的区别

| 场景 | `--rebuild` | 默认 | `--ensure` |
| --- | --- | --- | --- |
| 索引不存在 | 全量构建 | 全量构建 | **只警告，退出 0** |
| HEAD 一致 | 全量重建 | 直接返回 | 直接返回 |
| HEAD 前进 | 全量重建 | 按 `git diff` 增量 | 按 `git diff` 增量 |
| 记录的 HEAD 已不存在 | 全量重建 | 全量重建 | 全量重建 |
| 并发启动 | 无保护 | 无保护 | **`flock` 非阻塞** |

`--ensure` 是**启动路径专用**：索引不存在时只警告不构建，因为首次构建是
123 万文件 / 8 分钟，绝不能塞进启动流程。

「记录的 HEAD 已不存在」是必要分支：语料被 force push 或重新克隆后，
`git diff <旧HEAD> HEAD` 直接报错，索引会永远停在旧状态。`_has_commit()`
用 `git cat-file -e` 探测，失败则 `clear()` + 全量。

### 6.3 optimize 的代价

首版每次增量都调 `store.optimize()`。真实语料上实测：

```
单文件增量（1,230,851 文件 / 305,738 个 FTS 段）
  写入    1.6ms
  optimize 14.9s   ← 占总耗时 99%
```

`optimize` 要重写整棵段树，与增量大小无关。改为按改动量决定：
`changed >= max(200, 总数 * 1%)` 才合并。日常 `git pull`（几个文件）走轻量
路径。

改后同一场景：**14.9s → 0.28s**（含进程启动），索引写入 0.16s。

### 6.4 为什么读工作区而不是 git cat-file

实测：工作区直接读 **5,700 文件/秒**；`git cat-file --batch` 读 2,000 个文件
要 8.85s（约 226 文件/秒），慢 25 倍。语料工作区与 HEAD 一致（抽样 SHA1 比对
5/5 相同），所以直接读工作区。

### 6.5 为什么不用 git status

`git status` 要 stat 全部 104 万个文件，会跑很久，且需要写
`.git/index.lock`（沙箱下会被拦）。这里只用 `git ls-tree` 与
`git diff --name-status`，两者都只读 object 库、不写锁。

### 6.6 过滤规则必须与 vendor 逐条等价（不要「换算」）

vendor 的 `indexed_file()`（`mcp_server.py:260`）：

```python
path = f'{corpus}/{rel}'
return not (NOT_LAW.search(path) or not path.endswith('.md')
            or path.count('/') < 3 or rel.startswith(':'))
```

索引若多算或少算，`counts` / `paths` 会和 git grep 对不上。

**必须原样套用，不要做「相对路径换算」**。这里踩过两次：

| 写法 | 后果 |
| --- | --- |
| `rel.count('/') >= 2` | 漏收 `宪法/第067条.md` 等 145 个一级目录文件 |
| `rel.count('/') >= 1` | 仍漏收根目录 `COVERAGE.md` / `PLAN.md` |
| `NOT_LAW` 作用于 `rel` 而非完整 `path` | 多排除 `AGENTS.md`（vendor 会收录） |

两处反直觉的地方：

1. **深度条件恒不成立**。`china/national/acts` 自带 3 个斜杠，任何 path 都
   `>= 3`，`path.count('/') < 3` 永远 False。vendor 实际只按 `.md` /
   `NOT_LAW` / `:` 前缀三条过滤。
2. **`NOT_LAW` 的第 3 条分支永不生效**。`^(AGENTS|...|CITATION)\.md$` 的 `^`
   锚定完整路径，碰到 corpus 前缀就不匹配，所以根目录的 `COVERAGE.md` /
   `PLAN.md` / `AGENTS.md` 被 vendor 当条文收录。索引必须照做。

正确的实现（`build.py:indexed_file`）是拼接完整 path 后原样套用四条件。
`tests/test_index.py::test_indexed_file_matches_vendor_exactly` 直接
`import` vendor 的 `indexed_file` 逐条比对——因为「复刻一份等价规则」本身
就是错误来源，校验不能自证。

---

## 7. 启动集成

`scripts/dev/start-local.sh` 在起 MCP **之前**后台跑 `--ensure`：

```bash
LAW_INDEX_LOG="$LAW_MCP_LOG_DIR/index.log"
: >"$LAW_INDEX_LOG"
(cd "$LAW_MCP_DIR" && spawn_detached "$LAW_INDEX_LOG" \
  "$PYTHON_BIN" -m china_law_mcp.index.build --ensure) >/dev/null || \
  echo "  ⚠ 索引对齐未能启动，检索仍可用（走 git grep），详见 $LAW_INDEX_LOG"
```

**顺序不能反**：MCP 只在启动时挂载索引（`_mount_search_index` 检查 db 是否
已存在），所以必须先对齐再起服务。

**不阻塞是安全的**：SQLite WAL 下读写并发，增量期间检索读旧索引，结果最多
「略微陈旧」，不会错。

日志在 `logs/mcp_server_china-law-mcp/index.log`。

---

## 8. 实测数据

### 8.1 全量构建

| 版本 | 文件数 | 耗时 | 索引大小 |
| --- | --- | --- | --- |
| v1（仅 `bg`） | 1,230,851（含漏收） | 463.6s | 1,480 MB |
| v2（`bg` + `uni`） | 1,230,851 → 补录后 **1,230,998** | 502.9s | 2,122 MB |

v2 多花 39s / 多占 642 MB，换来单字查询可用（见 §3.5）。构建速率
v2 约 2,448 文件/秒。

### 8.2 准确性（索引 vs git grep 全量，v1 索引）

| 查询 | 索引 | git grep | 一致 |
| --- | --- | --- | --- |
| 违约金 | 1,004 | 1,004 | OK |
| 试用期 | 747 | 747 | OK |
| 不可抗力 | 4,209 | 4,209 | OK |
| 彩礼 | 240 | 240 | OK |
| 工伤 | 5,638 | 5,638 | OK |
| 离婚 | 1,423 | 1,423 | OK |
| 房屋租赁 | 2,252 | 2,252 | OK |
| 劳动合同 | 6,512 | 6,512 | OK |

**8 组零误差**（git grep 的 6,516 与索引 6,512 之差是 4 个 `README.md`，
`NOT_LAW` 规定排除，已逐文件核对）。

### 8.2.1 单字准确性（v2 索引，逐目录逐文件比对）

`query=法` 在四个大目录上做**文件级集合差**（不是只比条数）：

| 目录 | git grep | 索引 | 漏 | 多 |
| --- | --- | --- | --- | --- |
| 法律 | 13,956 | 13,784 | 172 | 0 |
| 行政法规 | 11,116 | 10,988 | 128 | 0 |
| 司法解释 | 9,302 | 9,295 | 7 | 0 |
| 地方 | 501,949 | 501,938 | 11 | 0 |

「漏」的 318 个文件**逐个核对，全部是 `README.md`**——正是 vendor 的
`NOT_LAW` / `indexed_file()` 要求排除的语料自身文档。索引在这些目录下
一个不该多的都没有（多 = 0）。

这个验证方式比只比条数严格得多：条数相同也可能「错了 3 个、漏了 3 个」，
集合差能抓住。

### 8.3 完整性（v2 索引，修复后）

用 **vendor 自己的 `indexed_file()`** 扫全库判定：

```
vendor 判定 1,230,998 / 索引实际 1,230,998 / 漏 0 / 多 0
```

**注意早期版本这个数字是 1,230,851，曾经也是「缺失 0、覆盖率 100%」——但那是
假的。** 校验脚本复用了构建脚本里写错的过滤规则，自证通过。实际漏了 147 个
文件（宪法 145 + 根目录 2）。详见 §6.6 与 accuracy-report.md §5.0。

教训：完整性校验不能复用被测代码的规则，必须直接调用 vendor 的实现。

### 8.4 分页正确性

页大小用 137（非整除数，更易暴露边界错误），全量翻到底：

| 查询 | 总数 | 翻页取回 | 重复 | 严格 UTF-8 升序 |
| --- | --- | --- | --- | --- |
| 违约金 | 1,004 | 1,004 | 0 | 是 |
| 试用期 | 747 | 747 | 0 | 是 |
| 合同法 | 1,386 | 1,386 | 0 | 是 |

### 8.5 端到端（业务层 `search_scope`，v2 索引，热态）

| 查询 | 耗时 | hits | 说明 |
| --- | --- | --- | --- |
| 违约金 | 0.28s | 291 | |
| 劳动合同 | 0.48s | 600 | |
| 不可抗力 | 0.51s | 481 | |
| 工伤 | 0.47s | 497 | |
| 合同 | 1.25s | 644 | 命中面大 |
| 法 | **4.8s** | 900 | 见下 |

`法` 是 4.8s 而非 0.1s，原因不是索引慢：单目录实测 0.57–0.65s（10 个目录
串行合计 5.68s），瓶颈在 vendor 单 worker 串行 + 单字命中 60 万个文件后
要逐批取行。索引把 31s 降到 4.8s（6.5 倍），但单字查询本身是「极宽查询」，
不追求亚秒。

作为对比，索引前 `违约金` 端到端是 28.6s。

### 8.6 首次检索慢：按日期树缓存（2026-12-04）

**现象**：前端显示「检索耗时 24.4 秒」，重启服务后第一次检索必现，第二次起 0.3s。

**根因不在索引**。索引层冷启动实测 `import 0.01s / Store() 0.00s / count 0.00s`。
慢在 vendor 的 `law.corpus_tree()`：

china-law 的 `law.in_order()` 返回 False（实测 74,294 个乱序事件、1,684 个追溯
修正、15,069 个路径移动、26 个撤回）。此时 `t_search_law` 会构建「按日期生效
的树」——对 123 万个文件逐个选版本，再 `git update-index` + `git write-tree`。
实测单次 **46–69 秒**。

而这个树只活在**进程内** `_CACHE`：

* `law._tree_store()` 用 `tempfile.mkdtemp()` 建临时对象目录，进程退出即删；
* `law.corpus_tree()` 只查 `_CACHE`，**不查** `corpus_tree_id()` 已落盘的
  `tree-ids-v1-*.json`。

于是每次重启 MCP 服务，第一次检索都要重付这笔成本。业务层 10 个目录并发，
但 vendor 单 worker 串行，第一个目录付建树成本，其余目录命中进程内缓存。

**修法**（`official.py` 的 `_mount_tree_cache`，vendor 零改动）：

1. 持久化 tree store：`law._TREES['dir']` 指向 `<acts_root>/../law-fts/trees`，
   并设 `GIT_ALTERNATE_OBJECT_DIRECTORIES`，让后续 git 命令能读到落盘对象。
2. 持久化 `_tree_days`：它要加载 24MB file-index（5.3s）+ 算 1,684 个 overlay
   结束日（4.8s），合计 10.4s。按 `corpus@pin` 缓存到 `trees/tree-days.json`。
3. `corpus_tree` 优先查盘上 tree-ids：`corpus_tree_id(..., build=False)` 命中
   `tree-ids-v1-*.json` 直接返回，不再建树。

缓存 key 都带 `corpus@pin`，语料更新（pin 变）后自动失效重建。

**实测**（query=违约金，scope=laws，真实 HTTP 链路）：

| 场景 | 修复前 | 修复后 |
| --- | --- | --- |
| 冷启动首次（无缓存） | 24.4s | 10.4s（一次性建缓存） |
| 重启后首次 | 24.4s | **0.94s** |
| 第二次起 | 0.30s | 0.31s |

冷启动那 10.4s 只在 `law-fts/trees/` 不存在时发生一次；之后每次重启都是亚秒。

---

## 9. 已知限制

| 限制 | 现状 | 解决方向 |
| --- | --- | --- |
| 索引与语料可能短暂不同步 | `start-local.sh` 启动时对齐；运行中 `git pull` 需下次启动才生效 | 定时任务或文件监听 |
| 不会自动全量重建 | 历史被改写时 `--ensure` 会全量（约 8 分钟），启动日志可见 | 可接受；全量不该静默发生 |
| 含分隔符的查询需读文件验证 | 每次 0.2–1.4s（原 47–55s），结果缓存 | 正确性优先；见 §4.1 |
| 含引号/破折号变体仍走 grep | 极少出现，走 `git grep` | 不复刻 vendor 的排版变体展开 |
| 只覆盖 `china/national/acts` | manifest 里 china 只有这一个 corpus | 新增语料时需扩展 `CORPUS` 常量 |
| 单字查询仍偏慢（4.8s） | 索引仅 0.6s/目录，瓶颈是 vendor 串行 + 命中面 60 万文件 | 需 vendor 支持多 worker；非索引侧能解 |
| 旧版索引需全量重建 | schema 1 → 2 无原地升级路径（FTS5 虚拟表不能加列） | 已用显式报错提示，不会静默产出错索引 |
| 按日期树缓存首次仍需 10.4s | `law-fts/trees/` 不存在时建一次（file-index 加载 + 建树） | 已持久化，之后重启亚秒；见 §8.6 |
