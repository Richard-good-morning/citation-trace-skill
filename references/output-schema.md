# 输出字段说明 / Output schema

`result.json` 的完整形态。若案例声明了 `output_contract`，顶层字段按契约投影，
完整结果仍保留在 `_canonical_result`，映射情况在 `_contract_coverage`。

## 顶层

| 字段 | 类型 | 说明 |
|---|---|---|
| `skill` | object | 名称、版本、入口脚本 |
| `case_id` | string | 案例标识；缺失时 `"unknown-case"` |
| `question` | object | `text` / `source` / `task_md`；问题无法解析时 `text=""` |
| `seed` | object | 种子识别全过程（见下） |
| `candidates` | array | 排序后的候选文献（默认前 60，`--top-k`） |
| `nodes` | array | 全量节点表（边表两端都能在这里或 `seed.resolved` 找到） |
| `key_prior_works` | object | 方法/数据出处**短名单**：`items[]`、判据 `criteria`、`note` |
| `edges` | array | 引用边（citing → cited） |
| `evidence` | object | 证据索引：每条可复核断言的来源与定位 |
| `queries` | array | 实际执行的操作记录（扩展、耦合查询、桥接、合并、停止） |
| `related` | object | 关联文献及信号 |
| `paths` | array | 路径与逐跳解释 |
| `network` | object | 聚类、奠基、桥接、热点 |
| `identity_merges` | object | 合并决策、冲突清单、建图期合并 |
| `data_quality` | object | 源数据异常：互相引用、撤稿、同名冲突、未解析标识 |
| `coverage` | object | 双向覆盖量、缺失项、材料情况、缺口 |
| `constraints` | object | 实际解析到的约束与未使用项 |
| `metrics` | object | 可本地测量的计数与耗时（不编 Precision/nDCG） |
| `sources` | object | 每个数据源的调用/错误/缓存统计 |
| `status` | object | 状态机、完成项、未完成项、错误、停止原因、预算 |
| `uncertainty` | array | 不确定性来源（逐条可读） |
| `limitations` | array | 方法边界 |
| `change_log` | array | 运行阶段变更记录（时间 + 动作 + 摘要） |
| `artifacts` | object | 产物路径（report/csv/paths/log/cache） |
| `runtime` | object | 起止时间、Python 版本、是否离线 |
| `_canonical_result` | object | 仅在契约投影时出现：完整结果 |
| `_contract_coverage` | object | 契约字段、映射、未映射、覆盖率 |

## seed

```jsonc
{
  "input": {"value": "10.1038/…", "kind": "doi", "source": "case.json:seed"},
  "resolved": {
    "node_id": "P0001", "title": "…", "authors": ["…"], "authors_short": "First et al.",
    "year": 2021, "venue": "Nature", "doi": "…", "pmid": "", "arxiv_id": "",
    "openalex_id": "W…", "type": "article", "cited_by_count": 12000,
    "reference_count": 80, "is_retracted": false,
    "sources": [{"source": "openalex", "source_id": "W…", "url": "…", "retrieved_at": "…"}],
    "abstract": "…（截断 1500 字）"
  },
  "resolution_evidence": [{"step": "resolve", "how": "live lookup by doi", "confidence": "high",
                            "source": "openalex", "title": "…", "doi": "…"}],
  "alternatives": [{"title": "…", "year": 2020, "doi": "…", "title_similarity": 0.86,
                     "why_non_selected": "lower title similarity / citation-agnostic tie-break"}],
  "versions_discovered": [{"openalex_id": "W…", "doi": "…", "year": 2017,
                            "venue": "…", "title_similarity": 1.0}],
  "ambiguous": false,
  "hints": [{"kind": "doi", "value": "…", "source": "case.json:seed"}]
}
```

`versions_discovered`：同题、同年±1 的其它索引记录被 `R6_seed_version_alias` 合并进种子；
它们的施引文献也算种子的前向引文（`coverage.seed_versions` 计数）。

`confidence`：`high`（标识符命中）、`medium`（标题检索命中）、`low`（本地材料兜底）。
`ambiguous=true` 表示存在相似度 0.72–0.95 的不同 DOI 候选，需人工判断。

## candidates[]

| 字段 | 说明 |
|---|---|
| `rank` | 1..n，严格连续 |
| `node_id` | 与 `nodes`/`edges` 一致 |
| `title` / `authors` / `authors_short` / `year` / `venue` | 题录 |
| `doi` / `pmid` / `arxiv_id` / `openalex_id` | 标识符（缺失即空串） |
| `type` | 源给的文献类型（article / preprint / dataset …） |
| `citation_direction` | `backward` / `forward` / `bidirectional` / `related` / `unclassified` |
| `depth` | 相对种子在图中的最小层数 |
| `relevance` / `relevance_band` | 0–1 排序分与 high/medium/low 分档 |
| `relevance_reasons` | 逐项加分/减分说明 |
| `reference_position` | 若该文献出现在种子参考文献表，给出序号（1 起） |
| `role_hint` / `role_hint_basis` | 关键词级角色提示（data/software/survey/prior/citing/related）及其依据 |
| `cited_by_count` | 源给出的总被引 |
| `is_retracted` | 源给出的撤稿标记（`null` = 源未提供） |
| `metadata_missing` | 缺失字段列表（`title` 缺失表示只有标识） |
| `alternate_ids` / `versions` | 合并进来的其它标识与版本记录 |
| `sources` | 该记录的来源与时间（最多 6 条） |
| `evidence` | 支撑题录的证据（source/url/locator/retrieved_at） |
| `found_via` | 发现路径（"reference list of P0001" / "cites P0001" / 关联信号） |

## edges[]

```jsonc
{"edge_id": "E00001", "citing_node": "P0001", "citing_title": "…", "citing_doi": "…",
 "cited_node": "P0002", "cited_title": "…", "cited_doi": "…",
 "relation": "reference|citation",
 "direction_relative_to_seed": "backward|forward|backward_chain|forward_chain",
 "sources": ["openalex"], "source_id": "W…", "url": "https://openalex.org/works/W…",
 "retrieved_at": "2026-…Z", "reciprocal": false}
```

方向语义：`backward` = 相对种子的第一层引用（种子引用对方）；`forward` = 对方引用种子；
`*_chain` = 更外层。`reciprocal` = 两条边同时存在（源数据里互相引用）。

## related.items[]

```jsonc
{"node_id": "P0031", "title": "…", "year": 2019, "doi": "…", "cited_by_count": 300,
 "signals": [{"kind": "bibliographic_coupling", "weight": 0.48,
              "evidence": {"shared_reference_count": 4,
                            "shared_reference_openalex_ids": ["W…"],
                            "shared_reference_nodes": ["P0006"],
                            "definition": "cites at least two of the seed's references"}}],
 "evidence": [ … ], "relation_evidence": [ … ],
 "why_related": "bibliographic_coupling (weight 0.48); author_overlap (weight 0.10)",
 "resource_type": "dataset"   // 仅当类型为 dataset/software/collection
}
```

## paths[]

```jsonc
{"target": "P0058", "target_title": "…", "target_doi": "…", "length": 1, "direct": true,
 "resolution": "already_in_graph|resolved_by_doi|resolved_by_title|auto_selected_related_work",
 "complete": true,                    // 无路径时为 false + note
 "hops": [{"from": "P0001", "to": "P0058", "from_title": "…", "to_title": "…",
            "citation_direction": "backward", "answer": "the previous paper cites the next one",
            "relation": "reference", "sources": ["openalex"], "edge_id": "E00057",
            "reciprocal": true, "note": "…", "evidence": {"url": "…", "retrieved_at": "…"}}]}
```

`answer` 固定两种表述：`forward` → "the next paper cites the previous one"；
`backward` → "the previous paper cites the next one"。方向与边表一致，可逐跳核对。

## network

| 字段 | 说明 |
|---|---|
| `clusters[]` | `cluster_id`、`size`、`label`（标题高频词）、`representative`、`members`（前 40） |
| `foundational_works[]` | `in_graph_in_degree`、`cited_by_count`、`score`、`why` |
| `bridging_works[]` | `betweenness`（0–1 归一）、`why` |
| `recent_hotspots[]` | `year`、`citations_per_year`、`why` |
| `summary` / `method` | 图规模、算法说明 |

## key_prior_works

```jsonc
{"count": 4,
 "criteria": ["reference position <= 10",
               "role_hint in (data_or_resource, software_or_tool)"],
 "items": [{"node_id": "P0102", "title": "…", "authors_short": "…", "year": 2010,
             "doi": "…", "venue": "…", "reference_position": 6,
             "role_hint": "prior_work",
             "why_shortlisted": "reference #6 in the seed's reference list",
             "caveat": "shortlist only: the seed's actual use still needs a full-text check",
             "evidence": [{"source": "openalex", "url": "…"}]}],
 "note": "ordered by the candidate ranking; absence of an item is not evidence that the seed used nothing else"}
```

短名单只做两件事：把种子参考文献前 10 位、以及标题/关键词像 dataset/software 的工作挑出来，
供人快速核对"方法/数据出处"。**它不声称种子真的用了这些工作**——`caveat` 每个条目都有。

## identity_merges
| 字段 | 说明 |
|---|---|
| `applied[]` | `kept`、`merged`、`rule`（R4/R5/identity_merge_group） |
| `candidate_merges[]` | 全部候选合并及相似度/年份差/作者重叠 |
| `conflicts[]` | 刻意不合并的记录（`same_title_different_work` / `near_identical_title_different_doi`） |
| `add_time_merges[]` | 建图时因"标题相同且年份相同"直接合并的记录 |
| `note` | 概率性规则的可复核声明 |

## status

```jsonc
{"state": "ok|partial|no_seed|no_data",
 "completed": ["…"], "not_completed": ["…"], "errors": ["…"],
 "stop_reasons": ["node_budget|time_budget|no_new_backward|no_new_forward|offline_mode|marginal_gain"],
 "budget": {"http_calls": 58, "max_http_calls": 700, "elapsed_s": 24.1,
             "time_budget_s": 240, "nodes": 371, "max_nodes": 400}}
```

状态判定：

1. 无种子 → `no_seed`（退出码 1）
2. 有种子但 `candidates` 为空 → `no_data`
3. 有结果且存在 `stop_reasons` 或源错误或离线 → `partial`
4. 其余 → `ok`

## 契约别名（`ctcore._ALIASES` 摘要）

| 契约字段可能写作 | 映射到 |
|---|---|
| `papers` / `results` / `documents` / `items` / `literature` / `候选文献` / `文献集` | `candidates` |
| `citation_graph` / `links` / `citations` / `references` / `引用边` / `引文网络` | `edges` |
| `nodes` / `works` / `graph_nodes` / `节点` | `nodes` |
| `related_works` / `similar` / `parallel_works` / `关联文献` | `related` |
| `merges` / `dedupe` / `duplicates` / `identity_resolution` / `去重` / `身份合并` | `identity_merges` |
| `paths` / `chains` / `routes` / `路径` / `引用链` | `paths` |
| `network_structure` / `clusters` / `communities` / `网络结构` / `聚类` | `network` |
| `provenance` / `sources` / `source_trace` / `证据` / `溯源` | `evidence` |
| `query_log` / `query_plan` / `search_steps` / `查询记录` | `queries` |
| `state` / `run_status` / `execution_status` / `运行状态` | `status`（字段名含 `state` 时取 `status.state`） |
| `uncertainties` / `limitations` / `caveats` / `局限` | `uncertainty` |
| `gaps` / `missing` / `omissions` / `遗漏` / `缺口` | `coverage` |
| `metrics` / `statistics` / `指标` | `metrics` |

未知字段填 `{"status": "unavailable", "reason": "…"}`，并在 `_contract_coverage.unmapped` 列出；
**不会**编造一个值。
