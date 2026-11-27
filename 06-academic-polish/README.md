# 写作02 · 学术语言润色

适用于 `product-arena-02-7051d92d`。Skill 负责理解任务并润色，Python 脚本预检原文和术语表，并审计完整润色稿与逐句说明。运行依赖为 Python 3.9+ 标准库。脚本读取本地文件，无需安装包、联网或登录。

## 最小编辑与可核验证据

- **原文是事实基线。** 对受识别或显式声明的公式、引用、图表指向、数字、单位、统计量和禁改文本，逐类别比较原始字串、出现次数和顺序。全文检查用于发现总体缺漏，句组检查用于发现实体在句间被移动。
- **改动可完整回放。** 每条 `edits` 行必须定位到全文中的原句和改句，按原文顺序排列。句间和段间原样保留，只有实际改动才填写。`difflib` 提供词级改动区块与未覆盖的句级差异，避免重复句对错位置，也能发现说明表漏记的改动。必要拆句或并句可使用连续句组。
- **核对证据强度与指代。** 在每个已对齐句组中比较否定、限定及因果或相关词的字面序列。保留的标记跨 `but`、`or`、`然而` 等仍存在的分句边界时也会报警。脚本为含此类标记的编辑返回 `semantic_review`，便于逐处人工确认适用对象、否定作用域、因果方向及比较条件。
- **跨句追踪术语。** 在未锁定的正文按最长词项匹配，比较每条修改前后术语概念的出现次数，再扫描全文中遗留的非首选拼写。术语目标保留用户指定的写法，允许小写词在句首采用首字母大写。冲突条目显式报告。

这些检查可以复用到模型生成、人工编辑或外部工具生成的润色稿。合成样例演示了如何复现对齐和错误拦截。字面护栏的覆盖范围受格式和词表限制。无定界符公式、自定义 LaTeX 宏、专有单位、体例特殊的引文和语义同形变化需要人工核验，识别出的特殊片段可以加入 `protected_spans`。

## CLI 示例

以下命令在 `06-academic-polish/` 内执行。原文应为保留原始空白和换行的文本快照。

```bash
python scripts/polish_diff_audit.py inspect --source examples/manuscript.txt --case examples/case.json --glossary examples/glossary.json
python scripts/polish_diff_audit.py audit --source examples/manuscript.txt --case examples/case.json --glossary examples/glossary.json --result examples/example_result.json
python examples/run_selftest.py
```

- `inspect` 返回编码、语种字形、句段计数、实体字符区间和冲突。字符区间从零开始，右端排除。case 中的 `source` 若指向 `.txt` 或 `.md`，快照解码后的内容须与该附件一致。附件路径相对于 case 文件解析。字符串形式的 `glossary` 声明 JSON 附件，显式传入的 `--glossary` 须与其一致。内联术语表支持源词到目标词的 JSON 对象，或由 `source`、`target` 组成的行数组。需保留冲突的多条原始记录时用行数组。
- `audit` 要求 `--case` 与 `--result`，核对 `case_id` 的值和 JSON 类型。`output_contract` 支持必填字段名列表、`required_fields`、`fields` 字段表、直接字段映射，以及包含 `required`、`properties` 等约束的 JSON Schema 子集。支持 `type`、`items`、`enum`、`const`、`additionalProperties`、`minLength` 和 `minItems`。契约可用 `result.json` 或 `result_json` 单键包装。其他约束由人工逐项核查。
- 默认结果字段为 `polished_text`、`edits`、`evidence_and_limits`、`status` 和 `status_reason`。对应的 `--text-field`、`--edits-field`、`--evidence-field`、`--status-field` 和 `--reason-field` 接受字段名或 JSON Pointer。`--report audit.json` 将诊断写入独立的 UTF-8 JSON 文件，缺省输出至标准输出。返回码 `0` 表示脚本检查通过，`1` 表示检测到违规，`2` 表示缺少可审计输入或发生读写错误。报告中的句序、行和列从一开始。
- `audit` 用原文回放每条编辑，并核对提交的 `sentence_locations`。仅审阅或问答时，在审计用 case 副本中设置 `"allow_rewrite": false`。默认状态为 `partial` 时，报告须对应术语冲突或证据中声明的 `unprocessed_sentences`，这些句子须保留原样。自定义状态的业务含义需人工核对。

## 异常处理

| 情况 | 处理与记录 |
| --- | --- |
| 超长输入 | 按章节拆分并保留段落顺序，持续保存阶段产物。复用术语和语域设定，合并后对全文回放。超预算时保留未处理的原文并标明范围，记 `partial`。 |
| 公式、引文和数字混杂 | 先锁定常见 LaTeX 公式、`\cite{}`、`[1–3]`、图表号、p 值和常见单位。手动补锁自定义命令、残缺定界符、特殊引用和领域单位。疑难片段保持原样并定位。 |
| 中英日混排 | 按实际任务和上下文核对各语段。字形统计会将纯汉字标为中日候选，有假名时提供日语线索。仅编辑授权部分。 |
| 术语冲突 | 报告源词和各候选目标，保留受影响的原文，继续其他可明确处理的句段。以 `partial` 记录未统一术语和待确认位置。 |
| 文体不明 | 沿用原文可辨识的学术文体，或使用中性学术语域。在证据与边界中注明采用的语域及依据。 |
| 编码异常、空输入或文件缺失 | 严格读入 UTF-8（可带 BOM）或带 BOM 的 UTF-16/32。报告替换字符、疑似乱码或解码位置。无法可靠恢复时记 `unable` 并说明需补充的原文。 |
| Python 不可用或契约超出脚本覆盖 | 对照全文、术语表和实际输出契约逐项人工核查，记录未核验项和状态。 |

## 合成输出示例（节选）

完整示例见 `examples/example_result.json`，包含四条修改和八处受保护实体。示例中的原文、数值和引文均为合成测试材料。

```json
{
  "original": "The scheduling setting was kept the same in all runs.",
  "revised": "The scheduler configuration was kept constant across all runs.",
  "edit_type": "Terminology and collocation",
  "rationale": "Applies the glossary term and expresses constancy idiomatically while retaining the scope of all runs."
}
```

示例结果的主结果为 `case_id` 和 `polished_text`，`edits` 及 `evidence_and_limits` 提供句段证据和边界，`status` 和 `status_reason` 记运行状态。正式运行使用实际 case 的契约。`GITHUB_URL.txt` 当前为约定占位，公开发布后方可填写可访问链接。
