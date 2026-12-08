# 示例 / Examples

这里的文件用来说明**输入形状**与**输出形状**，全部为合成示例：

| 文件 | 说明 |
|---|---|
| `case.example.json` | 一个最小的 `case.json`：种子 DOI、路径目标、约束、`output_contract` |
| `sample-result.excerpt.json` | 对应的输出节选（**合成值**，不是任何正式案例的结果） |

## 试跑

```bash
# 用示例案例跑真实检索（会联网；如只想看本地流程，加 --offline 并补一个 materials 目录）
python3 scripts/cttrace.py --case examples/case.example.json --out /tmp/example-out/result.json

# 只看字段形状：直接读 sample-result.excerpt.json
python3 -c "import json;d=json.load(open('examples/sample-result.excerpt.json'));print(list(d))"
```

注意：`sample-result.excerpt.json` 的 `_note` 字段明确标注它是示意数据。
真实运行的 `result.json` 不带 `_note`，且每条记录都带真实 `url` 与 `retrieved_at`。

## 用示例案例做离线演示

```bash
python3 scripts/cttrace.py --case tests/fixtures/local-case/case.json \
    --out /tmp/local-demo/result.json --offline
```

`tests/fixtures/local-case/` 里有完整的本地材料（Crossref 风格 JSON，含种子、参考文献与
一篇施引文献），可以直观看到 backward / forward 两个方向、边表和报告长什么样。
