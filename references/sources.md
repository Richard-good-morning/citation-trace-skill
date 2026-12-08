# 数据源 / Data sources

所有请求都带 `User-Agent: bohrium-citation-trace/1.0 (… mailto:…)`，响应按 URL 缓存
（`<work>/cache/`），并且只把**源真正返回的字段**写进结果。

## OpenAlex（首选）

- Base：`https://api.openalex.org`
- 取单篇：`/works/{openalex_id}`、`/works/doi:{doi}`、`/works/pmid:{pmid}`；
  仅 arXiv 号时用 `/works/doi:10.48550/arxiv.{id}`（多数预印本有该 DataCite DOI）。
- 批量：`/works?filter=ids.openalex:W1|W2|…&per-page=50&select=…`（每批 ≤ 50）。
- 引用：`/works?filter=cites:{W}&sort=cited_by_count:desc&per-page=…`
  （**每页最多 50 条**，所以每篇论文的施引是被截断的采样）。
- 交叉：`/works?filter=cites:{W_target},ids.openalex:W2|W3` 用于"桥接"与"集合内施引"。
- 相关：`/works/{W}?select=related_works`。
- 关键字段：`referenced_works`（**有序**，对应参考文献表顺序）、`cited_by_count`、
  `is_retracted`、`topics`、`keywords`、`primary_location`、`ids`、`authorships`、
  `abstract_inverted_index`。
- 限制：未认证请求共享每 IP 每日小额额度（响应 `meta.notice` 会提示）；用
  `OPENALEX_API_KEY` 可提高额度。字段必须在 `select` 白名单内（例如 `publisher`
  **不是**合法 select 字段，会整条 400）。

## Crossref

- Base：`https://api.crossref.org`
- 单篇：`/works/{doi}`，返回 `reference[]`（含 DOI 或 unstructured）、`relation`、
  `update-to`（撤稿/更正）、`is-referenced-by-count`。
- 标题检索：`/works?query.bibliographic=…&rows=3`。
- 用途：补全只有 DOI 的引用记录、撤稿/更正检测、出版社版本元数据。
- 限制：偶发 429（礼貌池也限速）；脚本退避重试 2 次后记错误并继续。

## Europe PMC

- Base：`https://www.ebi.ac.uk/europepmc/webservices/rest`
- 检索：`/search?query=DOI:"…"` / `EXT_ID:{pmid} AND SRC:MED` / `TITLE:"…"`。
- 引用：`/MED/{pmid}/references`、`/MED/{pmid}/citations`（各最多 100 条/页）。
- 用途：生物医学领域最可靠的 PMID 侧引文；对非生物医学论文常无记录。
- 限制：只覆盖 PMC/MED 收录；`citedByCount` 与 OpenAlex 可能不一致。

## arXiv

- Base：`http://export.arxiv.org/api/query`（Atom XML）
- 取单篇：`id_list=1706.03762`；检索：`search_query=ti:"…"`。
- 用途：预印本元数据、摘要；arXiv **不提供**引用关系。
- 限制：接口偶发超时；失败不影响 OpenAlex 路线（arXiv DOI 通常可被 OpenAlex 解析）。

## DataCite

- Base：`https://api.datacite.org`
- `/dois/{doi}`：数据集/软件 DOI 的元数据与 `relatedIdentifiers`（可指向论文）。
- 用途：方法/数据"真正来源"里的 dataset/software 标识。

## Semantic Scholar

未默认启用：无 API key 时 404/限流频繁，且本 Skill 不依赖它。若需要，可在
`ctcore.Http` 之上加一个适配器（`/graph/v1/paper/DOI:…`），复用相同缓存与预算控制。

## 缓存与重放

- 缓存文件：`<work>/cache/<sha1(url)[:2]>/<sha1(url)>.json`，内容
  `{url, retrieved_at, status, source, data}`。
- `--cache-ttl 0`（默认）= 本轮复用已有缓存（重跑秒级完成，且结果可复现）；
  `--cache-ttl 3600` = 超过 1 小时重新请求。
- 缓存命中会记入 `sources.*.cache_hits`；`retrieved_at` 保留**首次取回**时间，
  不会因为缓存命中而"刷新"。
- 想彻底重抓：换 `--work` 目录即可。

## 源选择策略

| 场景 | 优先顺序 |
|---|---|
| 有 DOI | OpenAlex（含 references）→ Crossref（撤稿/版本/摘要）→ Europe PMC |
| 只有 PMID | Europe PMC → OpenAlex |
| 只有 arXiv | OpenAlex（arXiv DOI）→ arXiv（摘要） |
| 只有标题 | OpenAlex 检索 → Crossref 检索 → Europe PMC 标题检索 → arXiv 标题检索 |
| 无网络 | 本地材料（Crossref/OpenAlex 响应、参考文献表、PDF 文本里的 DOI） |

每个源的调用数/错误数/最后错误都在 `result.json.sources` 里；某源整体不可用时
`status.state` 变 `partial`，`uncertainty` 与 `coverage.gaps` 会说明。
