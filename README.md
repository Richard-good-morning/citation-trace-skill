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

# 4) 离线 / 指定种子 / 指定路径目标 / 收紧预算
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
├── scripts/
│   ├── cttrace.py               # 入口与流程编排
│   ├── ctcore.py                # 缓存 HTTP、归一化、契约投影、审计日志
│   ├── ctsources.py             # OpenAlex/Crossref/EuropePMC/arXiv/DataCite/本地材料
│   ├── ctgraph.py               # 图、分阶段扩展、去重、关联、路径、网络指标
│   ├── selfcheck.py             # 结果自检
│   └── inspect_case.py          # 运行前诊断
├── references/
│   ├── method.md                # 算法与阈值、预算、复杂度
│   ├── output-schema.md         # 字段说明 + 契约别名表
│   ├── case-formats.md          # case.json 变体、材料解析约定、边界
│   ├── sources.md               # 数据源端点、限流、可用性
│   └── troubleshooting.md       # 排障手册
├── tests/
│   ├── run_tests.py             # 离线回归测试
│   └── fixtures/                # 合成案例（本地材料 / 去重与同名冲突）
└── examples/                    # 最小调用示例与示意输出（示例，不是正式结果）
```

## 关键设计

1. **方向来自数据**：`referenced_works` → backward，`cites:` → forward，绝不猜。
2. **分阶段预算**：向后 30% → 向前到 58% → 向后到 74% → 向前到 100%，
   避免高被引种子的参考文献把"谁在用它"挤没。
3. **可复核的去重**：硬键（DOI/arXiv/PMID）+ 受限软规则（标题/年份/作者），
   合并留 `versions`/`alternate_ids`，同名不同文写 `conflicts`。
4. **关联有信号**：共被引计数、共享参考文献数、作者/机构、主题先验，
   每个都带定义与计数，不拿"高被引"当相关。
5. **路径不编造**：图内 BFS + 一次桥接查询；仍不通就 `complete=false` 并说明。
6. **诚实状态机**：`ok / partial / no_seed / no_data`，配合 `coverage.gaps`、
   `uncertainty`、`status.stop_reasons`、`sources.*.errors`。

## 运行产物

| 文件 | 内容 |
|---|---|
| `result.json` | 结构化结果（按案例 `output_contract` 投影，完整版在 `_canonical_result`） |
| `report.md` | 人读报告：种子、双向扩展量、候选表、路径、关联、网络、去重、缺口 |
| `edges.csv` / `candidates.csv` | 边表与候选表（便于直接进表格/复核） |
| `paths.json` | 路径与逐跳方向、来源 |
| `run_log.jsonl` | 审计日志（扩展、空结果、停止、合并、桥接、源错误） |
| `run_summary.json` | 一行式摘要 |

## 测试

```bash
python3 tests/run_tests.py
```

覆盖：标识归一化、本地材料双向扩展、preprint/期刊版合并与同名冲突、
无种子时拒绝编造、`output_contract` 四种写法与别名映射、打包约束（≤50 个文本文件、
单文件 ≤500KB、合计 ≤2MB）。

## 扩展方式

- **加数据源**：在 `scripts/ctsources.py` 实现 `parse()` + 取数方法，返回
  `ctcore.blank_record()` 结构并写入 `sources`；在 `cttrace.py` 的 `resolve_seed`
  与 `Expander` 里挂上即可。
- **改去重规则**：`scripts/ctgraph.py::dedupe_graph`，规则名会写进结果。
- **改相关性**：`scripts/ctgraph.py::score_relevance`，每个因子都要写 `reasons`。
- **改契约别名**：`scripts/ctcore.py::_ALIASES`。

## 维护

- 版本 `1.0.0`；数据源字段以各 API 文档为准（OpenAlex 的 `select` 白名单、Crossref
  的 `update-to`、Europe PMC 的分页）。
- 变更时同步更新 `references/` 与 `tests/`，并跑一遍 `tests/run_tests.py`。
- 缓存位置：`--work`/`/app/work`；升级后建议换目录重抓，避免旧字段结构混入。

## 已知限制

不读全文、不做事实核验；施引列表按被引量截断；引文覆盖取决于数据源；
去重是保守的概率规则；无网时只覆盖案例自带材料。详见 `SKILL.md` 第 10 节。

## 作品链接

GitHub 仓库链接见提交目录的 `GITHUB_URL.txt`（本仓库根目录）。
