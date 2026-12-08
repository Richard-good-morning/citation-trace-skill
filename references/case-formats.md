# 案例输入格式 / Case formats

## 1. 目录约定

```
/input/
├── case.json       # 机器可读输入（种子、问题、约束、材料、契约）
├── task.md         # 人读任务说明（问题与 DOI 的兜底来源）
└── materials/      # 任意层级的材料文件（JSON/JSONL/BibTeX/RIS/CSV/TXT/MD/XML/PDF）
```

`case.json` 里的 `materials`/`data`/`files`/`corpus` 若是相对路径，按 `case.json` 所在目录解析；
未声明时扫描 `/input` 整个目录，但**跳过** `case.json` 自身与本次输出/缓存目录，
并跳过看起来像上一次 `result.json` 的 JSON（含 `_canonical_result`，或同时含
`skill`+`candidates`+`status`），防止"把结果当语料"。

## 2. `case.json` 变体

所有字段都做了容错，缺哪个都不影响运行。下面四种种子写法都支持：

```json
{"case_id": "c1", "seed": {"doi": "10.1038/s41586-021-03819-2"}}
{"case_id": "c1", "seed": "1706.03762"}
{"case_id": "c1", "seed_paper": {"title": "Attention Is All You Need", "arxiv_id": "1706.03762"}}
{"case_id": "c1", "doi": "10.1038/nature14539", "research_question": "…"}
```

种子提示的优先级：`doi → openalex → arxiv → pmid → title`。同一案例里出现多个标识时，
先解析出的强标识决定种子，其余仅用于补全元数据。

约束的常见写法：

```json
"constraints": {"year_from": 2017, "year_to": 2024, "max_results": 40, "depth": 2}
"constraints": {"scope": "2018-2024"}          // 字符串窗口
"constraints": {"year_from": ">=2019"}         // 比较式
"targets": ["10.1038/s41586-021-03828-1"]      // 或 target / path_to
```

`must_include` 目前只记录不强制过滤（无法无歧义解析），`exclude` 会按词面过滤并写入
`coverage.screened_out`。

**约束优先级（1.1.0 起）**：命令行显式参数 > 案例约束 > Skill 默认值。
具体地，`constraints.max_results` → `--top-k`、`max_depth` → 双向深度、
`per_node_forward` → 每篇施引上限；实际采用的值与来源会写进 `run_log.jsonl` 的
`budget` 事件，`status.budget` 里也能看到最终节点上限与耗时。

## 3. `output_contract` 四种写法

```jsonc
// A. 字段列表
"output_contract": {"fields": ["case_id", "candidates", "status"]}

// B. JSON Schema
"output_contract": {"type": "object",
                    "properties": {"case_id": {}, "paths": {}},
                    "required": ["case_id"]}

// C. 纯数组
"output_contract": ["case_id", "evidence"]

// D. 逗号/换行分隔字符串
"output_contract": "case_id, related, status"
```

契约也可以嵌在 `task` / `input` / `spec` / `requirements` 下（递归查找一次）。
字段名按 `references/output-schema.md` 的别名表映射；映射不到的字段写
`{"status": "unavailable", "reason": "…"}` 并在 `_contract_coverage.unmapped` 中列出。

## 4. 材料格式与解析约定

| 格式 | 解析方式 | 注意 |
|---|---|---|
| JSON | 识别 `message.items`（Crossref）、`results`（OpenAlex）、`referenceList`、以及任意含 `title` + 标识的对象；递归遍历，保留 JSON Pointer 作为 `locator` | 单文件 > 8MB 跳过并记错；若看起来像 `result.json` 跳过 |
| JSONL | 逐行解析 work-like 对象 | 坏行记 `invalid JSON at line N`，不中断 |
| BibTeX | 解析 `@type{key, field={…}}`，标题/作者/年份/DOI/期刊/摘要 | 只处理花括号字段 |
| RIS | `TY/ TI/ AU/ PY/ DO/ JO/ AB/ KW/ ER` | 缺 `ER` 时按块切分 |
| CSV/TSV | 表头嗅探，找 title/doi/year/venue/authors 列 | 无 title 列则跳过 |
| TXT/MD/XML | 只抽取文中出现的 DOI、arXiv 号（DOI 作为"仅标识"记录） | 不生成题录，不臆测标题 |
| PDF | `pypdf` → `PyPDF2` → `pdftotext` 依次尝试，抽文本中的 DOI/arXiv；同时保留一个 `pdf_document` 记录（含文本长度与前 1200 字） | 扫描件/无文本层 → `no extractable text`，绝不猜内容 |

材料里的参考文献数组（`references` / `reference` / `cited_by` / `citations`）会转成边：
`citing` 由所属记录的 DOI/title 推出，`cited` 支持 DOI 或标题键。若被引文献只有 DOI、
没有题录，会建一个"仅标识"节点，并在联网可用时用 Crossref 补全（`enrich_doi_only`），
补不到就保留并在 `coverage.unresolved_reference_records` 计数。

## 5. 材料中的"本地状态"

案例可能包含增量导入状态、抓取日志等（例如 `import_state.json`、`query_log.json`）。
本 Skill 的处理原则：

- 能识别为 work-like 的记录 → 入图；
- 明确的引用关系 → 入边；
- 只是状态/游标/时间戳的文件 → 不当作文献；若其中有 DOI 文本，按"仅标识"入图；
- 无法解析的文件 → 记入 `coverage.local_material.errors` 与 `run_log.jsonl`，不猜内容。

## 6. 已知边界

- JSON 递归识别 work-like 对象基于"有 title 且（有标识或字段数 > 5）"，极简对象可能漏识；
  漏识会在 `local_material.errors` 里以 `no work-like objects found` 暴露。
- 作者姓名解析是启发式（"Last, First" 或 "First Last"），复姓/单名可能不准；
  只用于身份合并的辅助判断与 `authors_short` 展示。
- PDF 文本提取受布局影响，多栏 PDF 的参考文献区可能抽取不全；DOI 抽取仍然可用。
- CSV 只按表头识别，列名非常规时可能无法解析（会跳过而不报错）。
