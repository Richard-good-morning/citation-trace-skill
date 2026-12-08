# 方法说明 / Method notes

本文件解释 `cttrace.py` 的算法实现，便于他人复核、复现与改进。所有阈值都写在代码里
（`scripts/ctgraph.py`、`scripts/cttrace.py`），此处是它们的**意图**与**边界**。

## 1. 图模型

- 节点 = 一篇文献（或一个只有标识的引用记录）。
- 边 = `citing → cited`，表示"引用者引用了被引者"。
  - 来自 OpenAlex `referenced_works`：`seed → ref`
  - 来自 OpenAlex `filter=cites:W…`：`citer → seed`
  - 来自本地材料的 `reference` 数组：`owner → ref`
- 相对种子的方向在查询时记录，不做事后猜测：
  - depth 1 向后 = 种子的参考文献；
  - depth 1 向前 = 引用种子的文献；
  - 更外层统一记 `*_chain`；
  - 只有关联信号、没有引用边 = `related`。
- 两个节点在源数据里互相引用时保留两条边，均标 `reciprocal: true`（见
  `data_quality.reciprocal_citations`）。典型来源：同期刊 companion paper、参考文献表瑕疵。

## 2. 扩展策略（为什么不会只取一层）

朴素 BFS 在"高被引种子"上会把预算全花在参考文献一侧（例如 200+ 条 refs），
导致"谁在用它"一条都没有。因此扩展是**分阶段 + 预算切分**：

| 阶段 | 节点预算份额 | 说明 |
|---|---|---|
| 向后 depth 1 | 30% | 种子的参考文献（每篇最多 80 条） |
| 向前 depth 1 | 到 58% | 施引文献按 `cited_by_count` 降序，最多 50 条 |
| 种子其它版本的施引 | 到 70% | 同题同年±1 的预印本/会议版/期刊版记录的施引文献 |
| 向后 depth 2 | 到 74% | 关键参考文献的参考文献（每篇最多 20 条，让预算铺开到更多节点） |
| 向前 depth 2 | 到 92% | 关键施引者的施引文献（每篇最多 20 条） |
| 剩余预算铺开 | 到 100% | 继续展开被上面阶段上限跳过的 frontier 节点（最多 6 轮），直到节点/时间预算真正用尽 |

depth 2 的单节点取数上限（20）比 depth 1 小，是因为 depth 1 的一篇论文动辄 50–200 条
参考文献；若沿用同样的上限，3–4 个节点就会吃掉整个深层层，导致"深而窄"的假覆盖。

**为什么还要"剩余预算铺开"**：阶段上限是为了防止某一侧饿死另一侧，但阶段结束时常常还剩
一部分预算。早先版本把它浪费掉了；1.1.0 把被上限跳过的 frontier 节点排队继续展开，
直到 `--max-nodes` 或时间预算真正到顶。`--max-nodes` 是软上限：一次批量查询最多带回 50 条，
所以最终节点数可能略超上限，`status.budget` 会同时给出 `nodes` 与 `max_nodes`。

**种子版本统一**：同一篇工作常被索引成多条记录（arXiv / 会议 / 期刊）。若案例给的是
arXiv 记录、而施引关系挂在会议记录上，前向追踪会静默少算。1.1.0 在种子解析后做一次
同题检索，把标题相似度 ≥ 0.94、年份差 ≤ 1 的其它记录以 `R6_seed_version_alias` 合并进
种子节点（保留 `verify` 证据），并把这些版本的施引文献也算作种子的前向引文；
`seed.versions_discovered` 与 `coverage.seed_versions` 记录这一动作。

每一阶段只扩展"上一层新增的节点"，并按 `relevance` 降序处理，保证高相关分支先展开。
阶段内若时间/节点预算用完，立即停增并记录 `stop_reasons`。

**停止规则**（任一命中即停并记录）：

1. `depth` 达到上限；
2. `len(nodes) >= node_cap`（分阶段上限或 `--max-nodes`）；
3. 剩余时间 < 8 s；
4. 某一层没有新增节点（源没有更多记录，或新增全部是已存在节点）；
5. 单层新增比例 < 4%（边际收益过低）。

**为什么每篇只取 40 条施引**：OpenAlex 每页 50 条；高被引论文的施引动辄上万条，
全量枚举既不可行也无意义。取"被引量最高"的一批是**有偏但可解释**的采样，
`coverage.gaps` 与 `uncertainty` 都会写明这一点。

## 3. 相关度评分（排序用）

```
relevance = 0.42·link + 0.24·topic + 0.16·impact + 0.10·author + recency − depth_penalty
```

- `link`：与种子直接相连 1.0；两跳 0.55；更远 0.25。
- `topic`：种子与候选的（OpenAlex topics + keywords + 标题词元）交集 / 较小集合大小，截断到 [0,1]。
- `impact`：`min(1, log10(1+cited_by_count)/4)`，只反映"被引规模"，不代表质量。
- `author`：共同作者姓氏 / 种子作者数。
- `recency`：仅施引方向，最多 +0.06，按年份线性衰减。
- `depth_penalty`：两跳 −0.04，更深 −0.09。

每项都写入 `candidates[].relevance_reasons`，例如
`"topic overlap 0.33 on neural, machine, translation (+0.08)"`。
**注意**：这是"这个邻域内谁更相关"的排序分，不是跨案例可比的质量分。

## 4. 身份合并

硬键：`DOI`、`arXiv`、`PMID`（归一化后精确匹配）。
软键（仅在建图与去重阶段）见 SKILL.md 第 5.2 节的 R0/R4/R5 表。

实现细节：

- 建图时 `Graph.find` 只在**标题完全相同且年份相同**（或年份未知）时直接合并，
  并记录 `identity_merges.add_time_merges`；
- 年份不同说明可能是 preprint/期刊版，交给显式的去重阶段（R4/R5），让合并**可见**；
- 去重阶段用 union-find 聚合，再按"记录完整度 ≥ 8 优先 → 保护种子 → 相关度 → 完整度"
  选择保留节点；
- 合并后：`alternate_ids`（被合并方的标识）、`versions[]`（DOI/年/venue/规则）、
  `merge_evidence`（规则与相似度）；
- 同名不同文（作者不相交且年份差 ≥ 3）→ `conflicts`，不合并；
- 不同出版社 DOI、无 preprint/同刊线索且相似度 < 0.99 → `conflicts`，不合并
  （这是"两篇不同的综述标题几乎一样"的常见陷阱）。

## 5. 关联文献发现

1. **共被引**：取图中 depth-1 的施引者（按被引量降序，最多 15 篇），读它们的
   `referenced_works`；若种子的 OpenAlex ID 在其中，则同一参考文献表里的其它文献
   记一次共被引。`co_cited_by_count` = 命中的施引者数，并给样例 `co_cited_by`。
2. **文献耦合**：查询"引用种子任一篇参考文献"的工作（`filter=cites:R1|R2|…`，最多 40 个
   参考 ID），取被引量最高 50 篇；每篇计算与种子共享的参考文献数，
   要求 `shared_reference_count ≥ 2`。分数 = `min(1, 0.12 × 共享数)`。
3. **主题先验**：OpenAlex `related_works`（最多 15 个），权重 0.2，明确标注
   `"topic-level prior only; not a citation link"`。
4. **作者/机构**：与种子共享作者（+0.1）或机构（+0.05），只在已收集邻域内计算。

每条关联结果都带 `signals[]`（kind / weight / evidence）与 `why_related` 字符串；
`related.signals_used` 汇总实际用到的信号。

## 6. 路径

- 图内 BFS（无向邻接，保留每条边的真实方向），`max_hops=6`。
- 每一跳输出：`from`、`to`、`citation_direction`、`answer`（自然语言方向说明）、
  `sources`、`edge_id`、`reciprocal`、`evidence.url`。
- 目标不在图中：先按 DOI/标题解析并加入图；仍不连通时做**一次**桥接查询：
  `filter=cites:<target>,ids.openalex:<graph ids>` —— "已在我图里的谁引用了目标"。
- 仍无路径 → 输出 `hops: []`、`complete: false`、`note` 说明原因。
  **不会**为了好看拼一条不存在的链。

## 7. 网络结构

| 指标 | 算法 | 用途 |
|---|---|---|
| 节点入度 | 图中被引次数 | 邻域内的重要性 |
| 介数 | Brandes（无向无权，`n ≤ 400`） | 桥接不同流派的节点 |
| 奠基工作 | `in_degree ≥ 2`（或入度≥1且总被引≥500）且 `year ≤ seed_year + 1` | 领域经典；**不允许**把近年综述误标为奠基 |
| 近期热点 | 施引方向 + `year ≥ max(seed_year, 当前年−4)` + 年均被引 | 近期活跃方向 |
| 聚类 | Louvain phase-1（模块度局部移动），**排除种子节点** | 方法流派；不去掉种子时它会铰接所有邻居，导致单一大社区 |

聚类命名 = 社区内标题高频词（去掉停用词与通用研究词）前 4 个；代表论文 = 社区内相关度最高者。
这是**可读的结构提示**，不是学科分类学。

## 8. 复杂度与预算

- 节点 ≤ 400 时：Brandes O(VE)，Louvain 多轮局部移动，BFS O(E)，纯 Python 均在秒级。
- 主要成本是网络请求：每篇被展开的节点 1 次请求（向后批量 50 个 ID/次，向前 1 次/节点）。
  默认 400 节点冷启动约 60–90 s（本机实测），命中缓存重跑 < 1 s。
- 缓存：`<work>/cache/<sha1前2位>/<sha1>.json`，含 URL、retrieved_at、status、data。
  缓存键是完整 URL，因此不同参数不会串味；`--cache-ttl` 控制是否复用旧响应。

## 9. 可复现性

- 每次运行写 `run_log.jsonl`（扩展、空结果、停止、合并、桥接、源错误）与
  `run_summary.json`（状态、计数、契约覆盖）。
- `result.json` 里 `sources` 记录每个源的调用数/错误数/缓存命中数，
  `edges[].url` + `retrieved_at` 可回到原始 API 响应。
- 相同 `case.json` + 相同缓存 → 相同结果（确定性排序：相关度、被引量、node_id 兜底）。
