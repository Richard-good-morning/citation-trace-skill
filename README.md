# citation-trace

一个可被 Agent 调用的**引文追踪与关联文献发现** Skill：从一篇种子论文出发，
向后找方法与数据出处，向前找后续改进与批评，用共被引/文献耦合/作者-机构信号发现
不直接相引的平行工作，并交付可核验的引用边、方向、路径与去重证据。

- 纯 Python 3 标准库，无第三方依赖；
- 支持在线数据源（OpenAlex / Crossref / Europe PMC / arXiv / DataCite）与
  案例本地材料（Crossref/OpenAlex 响应、BibTeX/RIS/CSV、PDF）；
- 每个结论都带来源 URL、检索时间与判定依据；空结果、限流、缺字段、同名冲突如实报告。

## 安装

把本目录整体放到 Agent 的 skills 目录即可（平台通常安装到 `/skills/weekly-skill`）：

```bash
cp -r citation-trace-skill /skills/weekly-skill
# 或者：在支持本地 skill 的 harness 里把本目录加入 skill 搜索路径
```

要求：Python ≥ 3.8。网络是可选的（`--offline` 只读本地材料）。

## 30 秒上手

```bash
# 1) 诊断：案例里有什么、种子识别到什么、材料能不能读
python3 scripts/inspect_case.py --case /input/case.json

# 2) 主流程（写出 result.json / report.md / edges.csv / candidates.csv / run_log.jsonl）
python3 scripts/cttrace.py --case /input/case.json --out /app/output/result.json

# 3) 自查（退出码 0 = 通过）
python3 scripts/selfcheck.py --result /app/output/result.json --case /input/case.json

# 4) 自评基准（非官方评分；衡量覆盖与遗漏，可对比改动前后）
python3 scripts/benchmark.py --out docs/benchmark-report.md

# 5) 离线 / 指定种子 / 指定路径目标 / 收紧预算
python3 scripts/cttrace.py --case /input/case.json --out /app/output/result.json --offline
python3 scripts/cttrace.py --case /input/case.json --out /app/output/result.json --seed 10.1038/nature14539
python3 scripts/cttrace.py --case /input/case.json --out /app/output/result.json --target 10.1038/s41586-021-03828-1
python3 scripts/cttrace.py --case /input/case.json --out /app/output/result.json \
    --max-nodes 150 --depth-forward 1 --per-node-forward 20 --time-budget 90
```

## 目录结构

```
citation-trace-skill/
├── SKILL.md                     # 执行契约：用途、流程、输入输出、异常、自查
├── CHANGELOG.md                 # 版本变更（1.1.0：预算铺开、种子版本统一、provenance 短名单、benchmark）
├── CONTRIBUTING.md              # 贡献规则与改动检查清单
├── LICENSE                      # MIT
├── scripts/
│   ├── cttrace.py               # 入口与流程编排
│   ├── ctcore.py                # 缓存 HTTP、归一化、契约投影、审计日志
│   ├── ctsources.py             # OpenAlex/Crossref/EuropePMC/arXiv/DataCite/本地材料
│   ├── ctgraph.py               # 图、分阶段扩展、去重、关联、路径、网络指标
│   ├── selfcheck.py             # 结果自检
│   ├── inspect_case.py          # 运行前诊断
│   └── benchmark.py             # 自评基准（curated key works vs 纯检索基线）
├── references/
│   ├── method.md                # 算法与阈值、预算、复杂度
│   ├── output-schema.md         # 字段说明 + 契约别名表
│   ├── case-formats.md          # case.json 变体、约束优先级、材料解析约定
│   ├── sources.md               # 数据源端点、限流、可用性
│   ├── troubleshooting.md       # 排障手册
│   └── benchmark-cases.json     # 自评种子与手工 key works（非 gold）
├── docs/
│   └── benchmark-report.md      # 最近一次自评报告（含逐条遗漏与原因）
├── tests/
│   ├── run_tests.py             # 离线回归测试
│   └── fixtures/                # 合成案例（本地材料 / 去重与同名冲突）
└── examples/                    # 最小调用示例与示意输出（示例，不是正式结果）
```

## 关键设计

1. **方向来自数据**：`referenced_works` → backward，`cites:` → forward，绝不猜。
2. **分阶段预算 + 剩余铺开**：向后 30% → 向前 58% → 种子其它版本 70% → 向后 74% →
   向前 92% → 剩余预算继续展开被跳过的 frontier，直到节点/时间真正用尽。
3. **种子版本统一**：同题同年±1 的预印本/会议/期刊记录合并进种子，避免"施引挂在另一条
   记录上"导致前向引文静默缺失。
4. **可复核的去重**：硬键（DOI/arXiv/PMID）+ 受限软规则（标题/年份/作者），
   合并留 `versions`/`alternate_ids`，同名不同文写 `conflicts`。
5. **关联有信号**：共被引计数、共享参考文献数、作者/机构、主题先验，
   每个都带定义与计数，不拿"高被引"当相关。
6. **路径不编造**：图内 BFS + 一次桥接查询；仍不通就 `complete=false` 并说明。
7. **诚实状态机**：`ok / partial / no_seed / no_data`，配合 `coverage.gaps`、
   `uncertainty`、`status.stop_reasons`、`sources.*.errors`。
8. **自评而不是自夸**：`scripts/benchmark.py` 用 curated key works 算召回并列出遗漏原因，
   与"只做普通检索"的基线对比；它不产生平台分数，也不冒充正式案例结果。

## 运行产物

| 文件 | 内容 |
|---|---|
| `result.json` | 结构化结果（按案例 `output_contract` 投影，完整版在 `_canonical_result`） |
| `report.md` | 人读报告：种子、双向扩展量、候选表、路径、关联、网络、去重、缺口 |
| `edges.csv` / `candidates.csv` | 边表与候选表（便于直接进表格/复核） |
| `paths.json` | 路径与逐跳方向、来源 |
| `run_log.jsonl` | 审计日志（扩展、空结果、停止、合并、桥接、源错误） |
| `run_summary.json` | 一行式摘要 |

## 测试与自评

```bash
python3 tests/run_tests.py                       # 离线回归，必须 0 失败
python3 scripts/benchmark.py --out docs/benchmark-report.md   # 自评（需联网）
```

回归测试覆盖：标识归一化、本地材料双向扩展、preprint/期刊版合并与同名冲突、
无种子时拒绝编造、`output_contract` 四种写法与别名映射、案例约束优先级、
provenance 短名单、打包约束（≤50 个文本文件、单文件 ≤500KB、合计 ≤2MB）。

自评基准最近一次结果：两个种子 key-work 召回均为 **5/6**，"只做普通检索"基线为 0/6；
遗漏两条经核对是数据源未连边（GPT-3 与 RoseTTAFold 的 OpenAlex 记录没有指向种子），
`docs/benchmark-report.md` 里逐条给出 DOI 与原因。

## 扩展方式

- **加数据源**：在 `scripts/ctsources.py` 实现 `parse()` + 取数方法，返回
  `ctcore.blank_record()` 结构并写入 `sources`；在 `cttrace.py` 的 `resolve_seed`
  与 `Expander` 里挂上即可。
- **改去重规则**：`scripts/ctgraph.py::dedupe_graph`，规则名会写进结果。
- **改相关性**：`scripts/ctgraph.py::score_relevance`，每个因子都要写 `reasons`。
- **改契约别名**：`scripts/ctcore.py::_ALIASES`。

## 维护

- 版本 `1.1.0`（变更见 `CHANGELOG.md`）；数据源字段以各 API 文档为准（OpenAlex 的 `select` 白名单、Crossref
  的 `update-to`、Europe PMC 的分页）。
- 变更时同步更新 `references/` 与 `tests/`，并跑一遍 `tests/run_tests.py`。
- 缓存位置：`--work`/`/app/work`；升级后建议换目录重抓，避免旧字段结构混入。

## 已知限制

不读全文、不做事实核验；施引列表按被引量截断；引文覆盖取决于数据源；
去重是保守的概率规则；无网时只覆盖案例自带材料。详见 `SKILL.md` 第 10 节。

## 许可

MIT，见 `LICENSE`。

## 作品链接

GitHub 仓库链接见提交目录的 `GITHUB_URL.txt`（本仓库根目录）。
