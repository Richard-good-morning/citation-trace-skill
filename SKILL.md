---
name: citation-trace
description: 以一篇种子论文为起点做引文追踪与关联文献发现（citation tracing / citation chasing）。沿参考文献向后找方法与数据出处，沿施引文献向前找后续改进、复现与批评，用共被引、文献耦合、作者/机构与主题关联发现不直接相引的平行工作，并给出可核验的引用边、方向、路径与去重合并证据。适用于“这篇论文的引用脉络/相关工作/谁在用/方法出自哪/两篇怎么连起来”这类任务，尤其是案例只提供 case.json + 本地 Crossref/EuropePMC 响应、参考文献表或 PDF 的场景。
---

# 引文追踪与关联文献发现 / Citation Tracing & Related-Work Discovery

给定一篇**种子论文**，把它周围的引用关系真正跑出来：向后（参考文献）找方法/数据出处，
向前（施引文献）找后续改进与批评，用共被引、文献耦合、作者/机构与主题信号找出**不直接相引**
的平行工作，并为每条结果保留**方向、来源、检索时间与判定依据**。

核心原则：

1. **不伪造文献**。每篇结果都必须能指回一次真实检索（OpenAlex / Crossref / Europe PMC /
   arXiv / DataCite 记录，或案例本地文件 + 定位）。
2. **方向来自数据**。只有源明确给出被引/施引时才断言方向；拿不到就写"方向未知"。
3. **去重不是隐藏**。合并 preprint/期刊版会留下规则、相似度与年份差；同名不同文**不合并**，
   而是作为冲突记录。
4. **空结果、缺元数据、限流、无权限都如实报告**，`status` 与 `coverage.gaps` 必须与结果自洽。

---

## 0. 执行契约 / How to execute（先读这一节）

被要求做引文追踪时，按下面顺序执行，**不要先写结论再补依据**：

1. **看输入**：`/input/case.json`（种子、问题、约束、`output_contract`）、`/input/task.md`、
   以及案例带的材料目录。不确定案例里有什么时先跑诊断：

   ```bash
   SKILL_DIR="/skills/weekly-skill"     # 平台安装位置；在本仓库里就是本 SKILL.md 所在目录
   python3 "$SKILL_DIR/scripts/inspect_case.py" --case /input/case.json
   ```

2. **跑主流程**（一条命令产出全部结果）：

   ```bash
   python3 "$SKILL_DIR/scripts/cttrace.py" --case /input/case.json --out /app/output/result.json
   ```

3. **读回 `result.json`**：确认 `seed.resolved` 是**对的那篇**（标题/DOI/年份），
   `status.state` 与结果量自洽，`coverage.gaps` 说清了没做到的部分。

4. **自查**：

   ```bash
   python3 "$SKILL_DIR/scripts/selfcheck.py" --result /app/output/result.json --case /input/case.json
   ```

   退出码 0 = 通过。若不通过，按第 8 节处理，不要靠改结论"修好"检查。

5. **回答里**引用 `candidates[].doi`、`edges[]`、`paths[].hops[].sources`，
   让评审能按来源回查；说明哪部分是已完成、哪部分受预算/接口限制。

失败或环境受限时不要硬撑：`--offline` 用本地材料、`--seed` 手动指定种子、
`--time-budget` 缩短预算先出**诚实的最小结果**（见第 7 节）。

---

## 1. 何时使用 / When to use

命中任一场景即适用：

- 任务要求"顺藤摸瓜"：从一篇论文找它的**参考文献脉络、后续工作、批评/复现、方法或数据集出处**；
- 要求**关联文献发现**：找出与种子不直接相引、但同属一条方法脉络的平行工作（共被引/耦合）；
- 要求**引用网络**：识别奠基性节点、桥接节点、近期热点、方法流派聚类；
- 要求**路径解释**：种子到某篇远端文献的引用链，逐跳标注方向与来源；
- 要求**去重与身份合并**：preprint / 会议版 / 期刊版 / 增补版合并，同名不同文区分；
- 输入是 `case.json` + `task.md` + 本地 Crossref/EuropePMC/OpenAlex 响应、参考文献表
  （BibTeX/RIS/CSV）、PDF 等材料，或可直接联网查开放引文索引。

不适用：全文精读与事实核验、写作润色、参考文献格式排版、抓取未授权全文。
本 Skill 输出的是**引文层证据**（谁引谁、为何相关、能否复核），不是论文结论。

---

## 2. 快速开始 / Quick start

```bash
# 标准入口（案例运行时）
python3 "$SKILL_DIR/scripts/cttrace.py" --case /input/case.json --out /app/output/result.json

# Windows / 无 python3 别名
python "$SKILL_DIR/scripts/cttrace.py" --case /input/case.json --out /app/output/result.json

# 只读本地材料（无网络 / 接口不可用 / 案例只给了本地响应）
python3 "$SKILL_DIR/scripts/cttrace.py" --case /input/case.json --out /app/output/result.json --offline

# 案例没给种子、或种子识别错：手动指定
python3 "$SKILL_DIR/scripts/cttrace.py" --case /input/case.json --out /app/output/result.json \
    --seed 10.1038/s41586-021-03819-2

# 指定要解释路径的目标文献
python3 "$SKILL_DIR/scripts/cttrace.py" --case /input/case.json --out /app/output/result.json \
    --target 10.1038/s41586-021-03828-1

# 预算紧张时先要最小可用结果
python3 "$SKILL_DIR/scripts/cttrace.py" --case /input/case.json --out /app/output/result.json \
    --max-nodes 150 --depth-forward 1 --per-node-forward 20 --time-budget 90
```

一次运行在 `--out` 所在目录写出：

| 文件 | 内容 |
|---|---|
| `result.json` | 结构化结果；案例声明了 `output_contract` 时按契约字段投影 |
| `report.md` | 人读版：种子身份、双向扩展量、排序候选、路径、关联文献、网络结构、去重与缺口 |
| `candidates.csv` | 候选表（rank / 方向 / 年份 / DOI / 相关度 / 依据 / 角色提示） |
| `edges.csv` | 引用边表（citing → cited、相对种子的方向、来源、检索时间） |
| `paths.json` | 路径与逐跳方向、来源、是否互为引用 |
| `run_log.jsonl` | 审计日志：每次扩展、每个空结果、每个停止规则、每次合并 |
| `run_summary.json` | 一行式运行摘要（状态、计数、来源调用） |

依赖：**仅 Python 3.8+ 标准库**。PDF 文本优先 `pypdf` / `PyPDF2` / `pdftotext`，
都没有时 PDF 记为 `PDF text not extractable`，不猜内容。

---

## 3. 处理流程 / Pipeline

1. **读案例**：解析 `case.json`（`case_id`、`research_question`、`seed`、`constraints`、
   `materials`、`output_contract`），`task.md` 兜底问题与 DOI；显式忽略
   `gold` / `answer` / `whiteboard` 等答案类字段（`strip_gold`）。
2. **扫本地材料**：递归读 JSON / JSONL / BibTeX / RIS / CSV / 文本 / PDF。JSON 里识别
   work-like 对象（Crossref `message.items`、OpenAlex `results`、通用 `title+doi`）；
   参考文献数组转成边；PDF 只提取其中出现的 DOI / arXiv 号，**不生成没有出处的题录**。
   自动跳过 `result.json` 这类上一次运行产物与自身输出目录，避免"把结果当语料"。
3. **种子识别**：按 `doi → openalex → arxiv → pmid → title` 的**特异性顺序**取提示，
   先匹配本地材料，再按源优先级解析（OpenAlex → Crossref → Europe PMC → arXiv → DataCite）。
   标题匹配只接受相似度 ≥ 0.75 的最佳项；相似但不等价的候选进入 `seed.alternatives`，
   多篇竞争时 `seed.ambiguous=true`，**不做猜测式合并**。
4. **方向感知扩展**（预算分阶段，防止参考文献多的一侧饿死另一侧）：
   - 向后 depth 1（种子参考文献）→ 向前 depth 1（施引文献）→ 种子的**其它版本**的施引 →
     向后 depth 2 → 向前 depth 2，最后用**剩余预算**继续铺开被阶段上限跳过的 frontier；
   - 每篇论文的施引列表按 `cited_by_count` 降序取前 `--per-node-forward` 条（种子层默认 50，
     更深层 20）；
   - 停止条件：深度上限、节点预算、时间预算、源无记录、frontier 全部展开——**每条都写进
     `status.stop_reasons` 与 `run_log.jsonl`**（`frontier_exhausted` 只记日志，不算截断）。
5. **身份合并**：DOI / arXiv / PMID 硬键先合；再做受限的标题+年份+作者软合并
   （规则见第 5 节）。合并保留 `versions`、`alternate_ids`、相似度与年份差；
   同名不同作者/年份的**不合并**，记为 `same_title_different_work` 冲突。
   种子本身还会做一次**版本统一**：同题、同年±1 的其它索引记录（预印本/会议版/期刊版）
   合并进种子节点（`R6_seed_version_alias`），这些版本的施引文献也算种子的前向引文。
6. **关联文献发现**：共被引（种子的施引者同时引用了谁）、文献耦合（谁与种子共享 ≥2 篇
   参考文献）、OpenAlex `related_works` 主题先验、作者/机构重叠。每个信号都带
   `definition` 与计数，绝不把"高被引"或"标题像"当相关性。
7. **路径解释**：在图内做 BFS（无向遍历、逐跳保留真实引用方向）；目标不在图中时先解析，
   仍不连通则做一次桥接查询（"谁引用了目标且已在我图里"）；**仍然没有就写"没有可证路径"**，
   不用看起来合理的链填补。
8. **网络结构**：Brandes 介数找桥接节点；入度×被引量找奠基工作（且年份不得晚于种子+1）；
   施引方向 + 近四年 + 引用速度找热点；Louvain（phase-1 模块度局部移动，去掉种子避免它把
   所有邻居粘成一个社区）找方法流派聚类，用标题高频词命名并给代表论文。
9. **排序**：`0.42×链接强度 + 0.24×主题重叠 + 0.16×被引量 + 0.10×作者重叠 + 近期加成 − 深度惩罚`
   （逐项写进 `relevance_reasons`，见第 6 节）。相关性只用于**排序这个已追踪到的邻域**，
   不是同行评议判断。
10. **写结果**：契约投影 + `report.md` + CSV/JSON 边表 + 审计日志；状态与缺口按第 7 节规则确定。

---

## 4. 输入 / Inputs

```
/input/
├── case.json          # 必需；缺失或损坏时用 --seed / --question 兜底，并记入 status.errors
├── task.md            # 可选：问题与 DOI 的兜底来源
└── materials/...       # 可选：Crossref/OpenAlex/EuropePMC 响应、BibTeX/RIS/CSV、PDF、笔记
```

`case.json` 常见字段（都可缺失，缺了不影响运行）：

| 字段 | 作用 |
|---|---|
| `case_id` / `id` | 结果标识，写进 `result.json` |
| `research_question` / `question` / `query` / `topic` | 研究问题（进 `question`） |
| `seed` / `seed_paper` / `paper` / `input` | 种子：可为 `{doi, arxiv_id, pmid, title}` 或直接给字符串 |
| 顶层 `doi` / `pmid` / `arxiv_id` / `title` | 同上，作为种子提示 |
| `targets` / `target` / `path_to` | 需要解释路径的目标文献（DOI/标题） |
| `constraints` / `filters` / `scope` | `year_from` / `year_to` / `max_results` / `depth` / `must_include` / `exclude`；`"2018-2024"`、`">=2019"` 也能解析 |
| `materials` / `data` / `files` / `corpus` | 材料目录或文件（相对路径按 `case.json` 所在目录解析） |
| `output_contract` / `output_schema` / `required_fields` | 输出字段契约（四种写法都支持，见 `references/case-formats.md`） |

**完整性红线**：`gold` / `reference_set` / `labels` / `answer` / `whiteboard` 一类字段被
`strip_gold` 丢弃，检索过程不看标准答案；`result.json` 里也不会出现它们。

材料支持：JSON、JSONL、BibTeX、RIS、CSV/TSV、TXT/MD、XML（仅抽 DOI）、PDF（尽力提取文本）。
单文件 > 8MB 的 JSON 跳过并在 `coverage.local_material.errors` 说明。

---

## 5. 关键方法 / Method notes（可复核的判定规则）

### 5.1 方向与边

- 边一律存为 `citing → cited`（"引用者 → 被引者"）。
- 相对种子的方向：种子的参考文献 = `backward`；引用种子的文献 = `forward`；
  再外一层分别记 `backward_chain` / `forward_chain`；只有关联信号没有引用关系 = `related`。
- 两篇文献在源数据里**互相引用**（常见于同期刊 companion paper 或参考文献表瑕疵）时，
  两条边都保留并标记 `reciprocal: true`，路径跳会注明，不静默择一。

### 5.2 身份合并规则

| 规则 | 触发条件 | 说明 |
|---|---|---|
| `R1_same_doi` | 归一化 DOI 相同 | 硬证据 |
| `R2_same_arxiv` | arXiv 号相同 | 硬证据 |
| `R3_same_pmid` | PMID 相同 | 硬证据 |
| `R0_same_title_same_year` | 归一化标题相同且年份相等/未知 | 建图时即合并，记 `add_time_merges` |
| `R4_title_version` | 标题相似度 ≥ 0.96、年份差 ≤ 1、作者重叠 ≥ 0.5 或第一作者相同 | preprint↔期刊版等；保留 `versions` |
| `R5_preprint_publisher` | 相似度 ≥ 0.92、年份差 ≤ 1、第一作者相同、作者重叠 ≥ 0.5、且至少一方是 preprint | 更保守的版本桥 |
| 冲突 | 标题近乎相同但作者不相交且年份差 ≥ 3；或**不同出版社 DOI、无 preprint/同刊线索、相似度 < 0.99** | **不合并**，写 `identity_merges.conflicts` |

合并后 `kept` 节点保留 `alternate_ids` 与 `versions[]`（含被合并版本的 DOI/年/venue/规则），
因此"同一篇的不同形态"可复核，而不是消失了。

### 5.3 关联信号

| 信号 | 定义 | 典型含义 |
|---|---|---|
| `co_citation` | 种子的施引者在其参考文献里同时引用了 X | 同属一个被引用的知识块 |
| `bibliographic_coupling` | X 与种子共享 ≥ 2 篇参考文献（`shared_reference_count`） | 同一方法/数据血统 |
| `openalex_related` | OpenAlex `related_works` 邻居 | **主题先验，非引用证据**，权重最低 |
| `author_overlap` / `institution_overlap` | 与种子共享作者/机构 | 同组后续工作 |

每个条目都带 `signals[].weight`、`signals[].evidence`（计数、样例 ID、定义）与
`relation_evidence`，可逐条复核。

### 5.4 相关度（排序用，非结论）

```
relevance = 0.42×link + 0.24×topic_overlap + 0.16×impact + 0.10×author + recency − depth_penalty
link         直接相连 1.0 / 两跳 0.55 / 更远 0.25
topic_overlap 标题+主题+关键词词元重叠（0–1）
impact       min(1, log10(1+cited_by_count)/4)
recency      仅施引方向、按年份递减（≤0.06）
depth_penalty 两跳 −0.04、更深 −0.09
```

`candidates[].relevance_reasons` 里逐项写明加/减了多少、依据是什么；`relevance_band`
只是高/中/低分档，`relevance` 不跨案例比较。

### 5.5 路径与网络

- 路径 = 无向 BFS 最短链，逐跳给 `citation_direction`（`forward` = 后一篇引用前一篇，
  `backward` = 前一篇引用后一篇）、`sources`、`edge_id`、`reciprocal`。
- 桥接：目标不在图中或不可达时，查"引用目标且已在我图里"的论文（一次交叉查询），
  找到就连一条边再算路径；找不到就 `complete: false` 并写明原因。
- 网络：介数（Brandes）= 桥接节点；入度×被引 = 奠基工作（年份必须 ≤ 种子年 + 1）；
  近四年施引 + 引用速度 = 热点；Louvain 社区 = 方法流派（标签取社区标题高频词）。

---

## 6. 输出 / Outputs

`result.json` 顶层（未声明契约时的完整形态，字段含义见 `references/output-schema.md`）：

```jsonc
{
  "skill": {"name": "citation-trace", "version": "1.1.0"},
  "case_id": "…",
  "question": {"text": "…", "source": "case.json:research_question", "task_md": "…"},
  "seed": {
    "input": {"value": "…", "kind": "doi|arxiv|pmid|title|openalex", "source": "case.json:seed"},
    "resolved": {"node_id": "P0001", "title": "…", "year": 2021, "venue": "…",
                 "doi": "…", "pmid": "…", "arxiv_id": "…", "openalex_id": "W…",
                 "authors_short": "…", "cited_by_count": 1234, "is_retracted": false,
                 "sources": [{"source": "openalex", "url": "…", "retrieved_at": "…"}]},
    "resolution_evidence": [{"how": "live lookup by doi (case.json:seed)", "confidence": "high"}],
    "alternatives": [], "ambiguous": false,
    "hints": [ … ]
  },
  "candidates": [{
    "rank": 1, "node_id": "P0007", "title": "…", "authors_short": "…", "year": 2022,
    "venue": "…", "doi": "…", "pmid": "", "arxiv_id": "", "openalex_id": "W…",
    "citation_direction": "backward|forward|bidirectional|related",
    "depth": 1, "relevance": 0.71, "relevance_band": "high",
    "relevance_reasons": ["direct citation link with the seed (+0.42)", "…"],
    "reference_position": 3,            // 在种子参考文献表中的序号（源给出顺序时）
    "role_hint": "prior_work|data_or_resource|software_or_tool|survey_or_review|citing_work|related_work",
    "role_hint_basis": "keyword match on title/keywords; not a full-text judgement",
    "cited_by_count": 210, "is_retracted": false,
    "metadata_missing": ["venue"],
    "alternate_ids": ["doi:10.…"], "versions": [{"doi": "…", "merged_because": "R4_title_version"}],
    "sources": [{"source": "openalex", "url": "…", "retrieved_at": "…"}],
    "evidence": [{"source": "openalex", "url": "…", "supports": "bibliographic metadata"}],
    "found_via": ["reference list of P0001"]
  }],
  "nodes": [{"node_id": "P0002", "title": "…", "year": 2019, "doi": "…",
             "direction": "backward", "depth": 1, "relevance": 0.4}],
  "edges": [{"edge_id": "E00001", "citing_node": "P0001", "cited_node": "P0002",
             "relation": "reference|citation", "direction_relative_to_seed": "backward",
             "sources": ["openalex"], "url": "…", "retrieved_at": "…", "reciprocal": false}],
  "evidence": {"count": 578, "by_kind": {"candidate_metadata": 69, "citation_edge": 503},
               "records": [{"kind": "citation_edge", "node_id": "P0002", "source": "openalex",
                            "url": "…", "supports": "P0001 cites P0002 (backward)"}]},
  "queries": [{"operation": "backward_expand", "detail": {"node": "P0001", "refs_listed": 80}}],
  "related": {"items": [{"node_id": "P0031", "why_related": "bibliographic_coupling (weight 0.48)",
                          "signals": [{"kind": "bibliographic_coupling", "weight": 0.48,
                                       "evidence": {"shared_reference_count": 4}}],
                          "relation_evidence": [ … ]}],
               "signals_used": ["co_citation", "bibliographic_coupling"]},
  "paths": [{"target": "P0058", "target_title": "…", "length": 1, "direct": true,
             "hops": [{"from": "P0001", "to": "P0058", "citation_direction": "backward",
                        "answer": "the previous paper cites the next one",
                        "sources": ["openalex"], "edge_id": "E00057", "reciprocal": true,
                        "evidence": {"url": "…"}}]}],
  "network": {"clusters": [{"cluster_id": "K1", "label": "protein, structure, prediction",
                             "size": 102, "representative": {"title": "…"}}],
               "foundational_works": [{"title": "…", "why": "7 in-graph citations and 137559 total"}],
               "bridging_works": [{"title": "…", "betweenness": 0.14}],
               "recent_hotspots": [{"title": "…", "citations_per_year": 210.0}]},
  "identity_merges": {"applied": [{"kept": "P0021", "merged": "P5273", "rule": "R4_title_version"}],
                       "conflicts": [{"kind": "same_title_different_work", "…": "…"}],
                       "add_time_merges": [ … ], "note": "…"},
  "data_quality": {"reciprocal_citations": [ … ], "retracted_works": [ … ],
                    "same_title_conflicts": [ … ], "unresolved_identifier_records": 0},
  "coverage": {"backward_nodes": 219, "forward_nodes": 134, "related_nodes": 25,
                "unique_records": 371, "raw_records": 812,
                "missing_metadata": {"venue": 12}, "gaps": ["…"], "local_material": { … }},
  "constraints": {"year_from": 2017, "max_results": 40, "targets": [], "…": "…"},
  "metrics": {"candidates": 50, "high_relevance": 17, "edges": 390, "nodes": 371,
               "runtime_s": 24.1, "source_calls": 58},
  "sources": {"openalex": {"calls": 51, "errors": 0, "cache_hits": 7, "last_error": null},
               "crossref": { … }, "europepmc": { … }, "local_material": { … }},
  "status": {"state": "ok|partial|no_seed|no_data",
              "completed": ["citation graph expanded around the seed (nodes=371)"],
              "not_completed": ["…"], "errors": [], "stop_reasons": ["node_budget"],
              "budget": {"http_calls": 58, "elapsed_s": 24.1, "nodes": 371}},
  "uncertainty": ["forward expansion uses OpenAlex cited-by with a per-node cap (40 …)", "…"],
  "limitations": ["Citation direction is asserted only where a source provides it.", "…"],
  "change_log": [{"at": "…", "change": "seed resolved", "detail": {"node": "P0001"}}],
  "artifacts": {"report": "…/report.md", "edges_csv": "…/edges.csv", "paths_json": "…/paths.json"},
  "runtime": {"started_at": "…", "finished_at": "…", "offline": false}
}
```

要点：

- `status.state`：`ok`（有结果且未触预算/源错误）、`partial`（有结果但触发了预算、离线、
  源错误等）、`no_seed`（种子没解出来）、`no_data`（种子有但邻域为空）。
  **`partial` 不是失败**，是"结果可用但覆盖有限"，具体限制在 `coverage.gaps`。
- `metrics` 不报 Precision@k / nDCG@k：没有标注集时这两个数只能编，所以只报可本地测量的量。
- `nodes` 是完整节点表（边表两端都能在 `nodes`/`seed` 里找到），`candidates` 是排序后的
  候选集（默认前 60，案例 `max_results` 优先）。两者 `node_id` 一致。
- `key_prior_works`：方法/数据出处**短名单**——判据只有两条（种子参考文献前 10 位、
  或标题/关键词命中 data/software），每条带 `why_shortlisted` 与"仅供阅读、需全文核实"的
  `caveat`；缺席不代表种子没用别的东西。
- `seed.versions_discovered`：被合并进种子的其它索引版本（预印本/会议版/期刊版）及相似度；
  `coverage.seed_versions` 是计数。这些版本的施引文献也计入前向引文。
- 所有时间戳是 UTC ISO-8601；`retrieved_at` 来自真实响应（缓存命中时是首次取回时间）。

### output_contract 投影

平台会核对案例原始 `output_contract` 的字段名。脚本自动兼容四种写法（字段列表 /
JSON Schema `properties` / 纯数组 / 逗号字符串，含嵌套位置），按语义别名映射：
`papers|candidates|results → candidates`、`citation_graph|links → edges`、
`provenance|sources → evidence`、`dedup|merges → identity_merges`、
`run_state → status.state` 等。映射详情写在 `_contract_coverage`；
确实无法映射的字段填 `{"status": "unavailable", "reason": "…"}`，**不编值**。
完整投影仍保留在 `_canonical_result`，便于人工复核。

---

## 7. 异常处理 / Failure handling

| 情况 | 行为 |
|---|---|
| `case.json` 缺失/损坏 | 继续跑（可用 `--seed`/`--question`），问题写进 `status.errors`；**不会**拿目录里任意 JSON 当种子 |
| 种子识别不出来 | `status.state=no_seed`，`candidates=[]`，报告写明候选标识与下一步（`--seed`）；退出码 1 |
| 种子识别有歧义 | 最佳匹配入 `seed.resolved`，其余入 `seed.alternatives`，`ambiguous=true`，不合并 |
| 只给了标题 | 先本地匹配，再 OpenAlex/Crossref/EuropePMC/arXiv 标题检索；相似度 < 0.75 视为未识别 |
| 本地材料为空/读不了 | 记入 `coverage.local_material.errors`；有网则照常在线扩展，无网则 `partial` 并说明 |
| 单个文件损坏/编码异常 | 跳过该文件，其余照常；`run_log.jsonl` 留记录 |
| PDF 无文本层 | 标 `no extractable text (scanned PDF? OCR needed)`，不猜内容 |
| 接口限流 / 5xx | 指数退避重试 2 次；仍失败则记 `sources.*.last_error`，`state=partial` |
| OpenAlex 无 API Key 的日额度用尽 | 后续请求失败并记录；可设 `OPENALEX_API_KEY` 或改用 `--offline` |
| 命名空间/权限不足 | 路径不存在写 `errors`，不中断其他材料 |
| 元数据缺失（无 DOI/年份/期刊） | 照常参与排序，`metadata_missing` 明示；缺 DOI 时去重退化到标题规则 |
| 同一篇 preprint/期刊版 | 合并并保留 `versions`/`alternate_ids`；同名不同文写冲突 |
| 两篇互相引用（companion paper） | 两条边都保留，`reciprocal=true`，路径跳注明 |
| 目标不可达 | `complete=false` + 原因（"无引用边连接/未解析"），**不编路径** |
| 节点/时间预算用尽 | 立即停增，落盘现有结果，`stop_reasons` 写明；先保证"可用 + 诚实" |
| 结果为空 | 空数组 + 明确原因（合法交付），不 padding |

**禁止**：为凑数补文献、补 DOI、补年份、补路径；把 `--offline` 的本地结果说成在线全量覆盖；
把示例输出当正式案例结果。

---

## 8. 自查 / Verify

```bash
python3 "$SKILL_DIR/scripts/selfcheck.py" --result /app/output/result.json --case /input/case.json
```

检查项（均为可复核项）：JSON 合法、有 `case_id`、契约字段齐全（含别名映射）、
`state` 与 `candidates` 自洽（`ok/partial` 不得为空）、每条候选有标题或标识且有来源 URL/ID、
rank 连续、相关度单调不增、结果内无重复 DOI、边的两端都在 `nodes`/`seed` 内、
路径逐跳连续且方向合法、被合并节点不再出现在候选里、声明的产物文件真实存在。
退出码 0 = 通过；`warning` 不阻断但要在回答里提。

`cttrace.py` 的退出码：`0` = 已写出结果（`ok` / `partial` / `no_data`，其中 `no_data`
是合法的空结果）；`1` = `no_seed` 或致命错误。**不要**因为退出码非 0 就重复跑同一条命令，
先看 `result.json.status` 与 `report.md`。

人工 30 秒复核：

1. `seed.resolved` 是不是案例里那篇（标题 + DOI + 年份）？
2. 随机抽 3 条 `edges[]` 打开 `url`，是否真是 citing → cited？
3. `coverage.gaps` 是否把预算截断、无施引记录、缺元数据都说清楚了？
4. `identity_merges.conflicts` 里被"刻意不合并"的是否确实不是同一篇？

### 自评基准（可选，不是评分）

```bash
python3 "$SKILL_DIR/scripts/benchmark.py" --out docs/benchmark-report.md
```

用两个种子 + 手工 curated key works 跑真实流程，与"只做普通检索"的基线对比召回，
并逐条列出遗漏及原因（源未连边 / 预算未覆盖）。最近一次结果见
`docs/benchmark-report.md`；它衡量的是**覆盖**，不是平台分数，也不能当正式案例结果。

---

## 9. 参数 / Options

| 参数 | 默认 | 说明 |
|---|---|---|
| `--case` | `/input/case.json` | 案例文件 |
| `--input` | 空 | 额外材料根目录（可重复） |
| `--out` | `/app/output/result.json` | 结果路径（给目录则写 `<dir>/result.json`） |
| `--work` | `/app/work` 或系统临时目录 | 缓存/工作目录（缓存使重跑秒级完成） |
| `--seed` | 空 | 覆盖种子（DOI / arXiv / PMID / 标题） |
| `--question` | 空 | 覆盖研究问题 |
| `--target` | 空 | 要解释路径的目标文献（可重复） |
| `--max-nodes` | 600 | 图节点上限（软上限：一个批量可能超 50）；案例给出更小值时以案例为准 |
| `--depth-backward` / `--depth-forward` | 2 / 2 | 双向扩展深度（案例 `max_depth` 优先于默认） |
| `--per-node-forward` | 50 | 每篇论文取多少条施引（按被引量降序；更深层固定 20） |
| `--top-k` | 60 | `candidates` 返回条数（**案例 `max_results` 优先**；`nodes` 仍是全量） |
| `--time-budget` | 300 | 秒；到时按当前进度收尾 |
| `--offline` | 关 | 不访问网络，只用本地材料 |
| `--no-related` | 关 | 关闭关联文献发现 |
| `--cache-ttl` | 0 | 0 = 本轮复用任何已有缓存；>0 = 超过该秒数重新请求 |
| `--quiet` | 关 | 不打印 stderr 进度 |

环境变量：`OPENALEX_API_KEY`（可选，提高 OpenAlex 额度）、`CT_MAILTO`（礼貌池邮箱）、
`CT_WORK_DIR`（覆盖缓存目录）。

---

## 10. 限制 / Limits（必须对用户说明）

- **只追踪被索引的引文关系**：OpenAlex/Crossref/EuropePMC 的引文覆盖不完整，新预印本常
  没有施引记录；本 Skill 不会声称"最新"或"全量"。
- **施引列表有取数上限**：种子层默认只取被引量最高的 50 条施引，更深的层每篇 20 条
  （`--per-node-forward` 可调种子层），被引量低的施引工作**不会**被枚举，`coverage.gaps` 里写明。
- **节点上限是软上限**：一个批量查询最多带回 50 条，因此 `nodes` 可能略超 `--max-nodes`；
  `status.budget` 里两个数都给出。
- **不读全文**：方法/数据"出处"来自引用位置与题录层面的线索（`role_hint` 仅关键词提示），
  不是逐句理解；涉及"这篇到底用了哪个数据集"需要人工看原文。
- **去重是概率性的**：R4/R5 基于标题+年份+作者，已尽量保守并逐条留证，但仍可能有误合/漏合。
- **撤稿检测依赖源标记**：`is_retracted` 来自 OpenAlex / Crossref 更新关系；没有标记不等于没撤稿。
- **网络环境**：无网时只能覆盖案例自带材料，`state=partial`；不会假装查过在线数据库。
- 不生成参考文献格式、不做事实核验、不评价论文质量。

---

## 11. 最小调用示例 / Minimal example

> 以下为**示例**，用来说明接口与输出形状，**不是任何正式案例的结果**。

输入（`/input/case.json`）：

```json
{
  "case_id": "demo-001",
  "research_question": "What does this seed build on, and who reuses it?",
  "seed": {"doi": "10.1234/demo.seed.2020"},
  "targets": ["10.1234/demo.far.2023"],
  "constraints": {"max_results": 20},
  "output_contract": {"fields": ["case_id", "seed", "candidates", "edges", "paths", "status"]}
}
```

调用：

```bash
python3 "$SKILL_DIR/scripts/cttrace.py" --case /input/case.json --out /app/output/result.json
```

输出（节选，`result.json`）：

```json
{
  "case_id": "demo-001",
  "seed": {"resolved": {"node_id": "P0001", "title": "A demo seed paper", "year": 2020,
                         "doi": "10.1234/demo.seed.2020",
                         "sources": [{"source": "openalex", "url": "https://api.openalex.org/works/W1"}]}},
  "candidates": [
    {"rank": 1, "node_id": "P0002", "title": "The method the seed builds on", "year": 1998,
     "doi": "10.1234/demo.method.1998", "citation_direction": "backward", "reference_position": 3,
     "relevance": 0.62, "role_hint": "prior_work",
     "relevance_reasons": ["direct citation link with the seed (+0.42)"]}
  ],
  "edges": [
    {"edge_id": "E00001", "citing_node": "P0001", "cited_node": "P0002", "relation": "reference",
     "direction_relative_to_seed": "backward", "sources": ["openalex"],
     "url": "https://openalex.org/works/W1", "retrieved_at": "2026-01-01T00:00:00Z"}
  ],
  "paths": [
    {"target": "P0009", "length": 2, "direct": false,
     "hops": [{"from": "P0001", "to": "P0002", "citation_direction": "backward",
                "sources": ["openalex"]},
              {"from": "P0002", "to": "P0009", "citation_direction": "forward",
                "sources": ["openalex"]}]}
  ],
  "status": {"state": "ok", "completed": ["citation graph expanded around the seed (nodes=37)"],
              "not_completed": [], "errors": [], "stop_reasons": []}
}
```

终端同时打印一行摘要：

```json
{"ok": true, "state": "ok", "case_id": "demo-001", "seed": "A demo seed paper",
 "candidates": 20, "edges": 41, "paths": 1, "merged": 1, "runtime_s": 18.4}
```

---

## 12. 资源清单 / Files

| 路径 | 说明 |
|---|---|
| `SKILL.md` | 本文件：用途、流程、输入输出、异常、自查 |
| `scripts/cttrace.py` | 入口：读案例 → 种子解析 → 双向扩展 → 去重 → 关联 → 路径 → 网络 → 落盘 |
| `scripts/ctcore.py` | 基础库：缓存 HTTP、标识归一化、相似度、去重记录合并、契约投影、审计日志 |
| `scripts/ctsources.py` | 数据源适配器：OpenAlex / Crossref / Europe PMC / arXiv / DataCite / 本地材料 |
| `scripts/ctgraph.py` | 图与算法：方向感知分阶段扩展（含剩余预算铺开、种子版本施引）、身份合并、共被引/耦合、路径、介数、Louvain |
| `scripts/selfcheck.py` | 结果自检（结构 + 契约 + 一致性 + 可核验性） |
| `scripts/inspect_case.py` | 运行前诊断：案例字段、契约、种子提示、材料解析结果、源可达性 |
| `scripts/benchmark.py` | 自评基准：人工 curated key works 的召回 vs 纯检索基线（不是评分） |
| `references/method.md` | 算法细节、公式、停止规则、复杂度与预算 |
| `references/output-schema.md` | 全部字段含义、契约别名表、合法状态 |
| `references/case-formats.md` | `case.json` 变体、材料格式解析约定与已知边界 |
| `references/sources.md` | 各数据源端点、限流、字段、可用性与替代方案 |
| `references/troubleshooting.md` | 常见失败模式与处置流程 |
| `references/benchmark-cases.json` | 自评用的种子与手工 key works（非官方案例、非 gold） |
| `docs/benchmark-report.md` | 最近一次自评报告（含命中/遗漏与原因） |
| `tests/run_tests.py` | 离线回归测试（标识归一化、本地双向、去重/冲突、无种子拒绝、契约四态、约束优先级、provenance、打包约束） |
| `tests/fixtures/…` | 合成案例：本地材料、去重/同名冲突 |
| `examples/…` | 最小调用示例与示意输出（明确标注为示例） |
| `README.md` / `CONTRIBUTING.md` / `CHANGELOG.md` / `LICENSE` | 安装、贡献、版本变更、许可 |

版本 `1.1.0`；仅依赖 Python 3.8+ 标准库；单次运行默认 ≤ 300 s（`--time-budget`）。

---

## 13. 语言与重跑 / Language bridge

案例问题常是中文，而被引文献几乎全是英文题录。脚本**不依赖问题语言**（追踪靠种子标识与
引用关系，不靠关键词检索），因此中文案例可以直接跑。若案例只给了中文标题作为种子，
`seed.alternatives` 或 `status.errors` 会提示"标题未匹配到可信记录"，此时由 Agent
把标题译成英文再用 `--seed "<English title>"` 重跑一次，并在回答里注明做过翻译重跑：

```bash
python3 "$SKILL_DIR/scripts/cttrace.py" --case /input/case.json --out /app/output/result.json \
    --seed "English translation of the seed title"
```

两次运行都以真实检索为证据来源，第二次覆盖第一次的结果，不需要隐藏。
