# 排障 / Troubleshooting

按"现象 → 先看哪里 → 处置"组织。所有诊断都是只读的，不会改动结果。

## 退出码约定

| 退出码 | 含义 |
|---|---|
| 0 | 跑完并写出了 `result.json`：`ok` / `partial`（有结果但覆盖有限）/ `no_data`（种子已知但邻域为空） |
| 1 | 没能完成任务：`no_seed`（种子识别不出来），或参数/IO 致命错误 |

`no_data` 是**合法的空结果**，不是失败；`report.md` 与 `coverage.gaps` 会说明为什么空。
`selfcheck.py` 用 0/1 表示结构检查通过/失败，与上面的业务状态无关。

## 0. 先跑诊断

```bash
python3 scripts/inspect_case.py --case /input/case.json
```

它会打印：案例字段、`output_contract` 字段、识别到的种子提示、材料根目录、每个材料文件
解析到多少条记录、失败文件、OpenAlex 是否可达。**没有种子提示**和**材料为空**是两类
最常见的问题，诊断能一眼分开。

## 1. `state=no_seed`（种子里没解出来）

| 检查 | 处置 |
|---|---|
| `result.json.seed.hints` 是否为空 | 案例没给任何标识：用 `--seed <DOI/arXiv/PMID/英文标题>` |
| `hints` 有 DOI 但 `resolution_evidence` 只有 `seed_title_weak` | 标题太泛/翻译问题：换英文标题或直接给 DOI |
| `hints` 有 arXiv 号但没解析 | 确认是 `1706.03762` 形式；脚本会自动尝试 `10.48550/arxiv.{id}` |
| 有网但所有源都报错 | 看 `sources.*.last_error`（可能是 OpenAlex 日额度、代理、DNS） |
| 无网 | `--offline` + 本地材料；本地材料必须包含该文献的题录或 DOI |

注意：`no_seed` 时 `candidates=[]`，**不会**拿目录里任意 JSON 当种子；退出码 1 是设计行为。

## 2. `state=no_data`（种子有，但邻域为空）

- 常见原因：种子是很新的预印本，索引里还没有施引记录，且它的参考文献也不在任何源里。
- 看 `run_log.jsonl` 的 `no_references` / `no_citations` 事件，以及 `seed.resolved.openalex_id`。
- 处置：确认 `openalex_id` 非空（为空说明种子只解析到题录）；换 `--seed` 到已正式发表的
  版本（DOI）；或接受"暂无引文记录"并如实报告。

## 3. 种子识别对了，但方向反了 / 出现互相引用

- 先在 `data_quality.reciprocal_citations` 里看是否本就互相引用（companion paper、
  参考文献表瑕疵）。这类情况两条边都保留，`paths[].hops[].reciprocal=true`，不是 bug。
- 若某条边方向明显不对，看 `edges[].url` 打开原始 API 记录：
  - `direction_relative_to_seed=backward` 只能来自 `referenced_works`；
  - `forward` 只能来自 `cites:` 查询；
  - 本地材料来自该记录自己的 `reference` 数组。
- `--offline` 时方向完全取决于案例材料；材料里 `references` 写反了，结果就会反。

## 4. 只追踪到参考文献，没有施引文献

- 看 `status.stop_reasons` 是否有 `node_budget`：说明预算在向后阶段用完。
  处置：`--max-nodes 600`、或 `--depth-backward 1` 把预算让给向前。
- 看 `sources.openalex.errors`：额度/限流导致 `cites:` 查询失败。
- 看 `run_log.jsonl` 的 `no_citations`：该论文在 OpenAlex 确实没有施引记录。

## 5. 结果里出现不该合并的论文 / 该合并的没合并

- `identity_merges.conflicts` 是被**刻意分开**的（同名不同文、不同出版社近似标题）。
- 若确实误合：看 `candidates[].merge_evidence` 与对应 `versions[]`，规则名（R4/R5）
  与相似度都在里面；可在本地复现时把 `--offline` 关掉重跑对照。
- 规则阈值在 `scripts/ctgraph.py::dedupe_graph`，调高 `sim` 下限可更保守。

## 6. 接口报错

| 错误 | 含义 | 处置 |
|---|---|---|
| `HTTP 400 … is not a valid select field` | OpenAlex select 字段不合法 | 已修复过 `publisher`；自定义字段时查 OpenAlex 文档 |
| `HTTP 429` | Crossref/OpenAlex 限流 | 脚本会退避重试；仍失败则结果标 `partial`，稍后重跑命中缓存即可 |
| `HTTP 404` on `/works/doi:` | DOI 不在该源 | 换源（Crossref / Europe PMC / arXiv），或接受缺失 |
| OpenAlex `meta.notice` 提到日额度 | 无 API Key 共享额度用尽 | 设 `OPENALEX_API_KEY`；或 `--offline` 用已有缓存 |
| `PDF text not extractable` | 扫描件 / 无 PDF 文本库 | `pip install pypdf`，或接受"只有 DOI 被抽取" |
| `cache write failed` | 缓存目录不可写 | 换 `--work` 到可写目录；不影响结果正确性 |

## 7. 输出契约字段缺失

- 看 `result.json._contract_coverage`：`declared_fields` / `mapped` / `unmapped`。
- `unmapped` 非空说明案例要了一个本管线不产出的字段名；该字段的值为
  `{"status": "unavailable", "reason": "…"}`，这是**诚实声明**，不是漏做。
- 若字段明显同义（例如 `papers`、`citation_graph`），说明别名表没覆盖：
  在 `scripts/ctcore.py::_ALIASES` 增加别名即可，不需要改流程。

## 8. 自查不通过（selfcheck 退出码 1）

| 报错 | 原因 | 处置 |
|---|---|---|
| `declared output_contract field missing` | 投影漏字段 | 看 `_contract_coverage`；确认案例契约解析是否读到了字段名 |
| `edge … references a node outside the result set` | `nodes` 未包含某个边端点 | 通常发生在手工改过结果；重跑生成 |
| `path hops are not contiguous` | 路径构造异常 | 重跑；若复现，记录 case 与 seed 反馈 |
| `duplicate DOI survived de-duplication` | 去重未覆盖 | 看两条记录的标识是否都缺失（只有标题时无法硬合并） |
| `state=ok but candidates is empty` | 状态判定异常 | 重跑；检查 `candidates_from_graph` 的过滤条件 |

## 9. 运行时间过长

- 默认 300 s 上限、600 节点，冷启动约 100–150 s（500–650 节点）。超时通常意味着节点预算过大或网络慢。
- 先出最小结果：`--max-nodes 150 --depth-forward 1 --per-node-forward 20 --time-budget 90`。
- 命中缓存后重跑一般 < 1 s；调试阶段尽量复用 `--work`。
- `nodes` 偶尔略超 `--max-nodes`：一次批量查询最多带回 50 条，上限是软上限，不是 bug。

## 9b. 想对比"改动有没有变好"

```bash
python3 scripts/benchmark.py --out docs/benchmark-report.md      # 自评，非平台评分
python3 tests/run_tests.py                                       # 离线回归
```

benchmark 会逐条列出 curated key works 的命中/遗漏与原因（源未连边 vs 预算未覆盖）。
改阈值、改预算、改去重规则后先看这两条，再考虑提交。

## 10. 反馈信息（提交问题时请附上）

`result.json` 的 `status`、`sources`、`coverage.gaps`，`run_summary.json`，
以及 `run_log.jsonl` 中最后 30 行。**不要**粘贴含敏感凭据的完整缓存文件。
