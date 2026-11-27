# 写作08｜引言与相关工作写作

赛事题目 `product-arena-04-4b82ad21`。适用于基于手稿、方法实验材料和指定文献库写作或重组论文引言与相关工作，以及研究空白论证和贡献审计。

## 校验带来的使用增益

| 写作任务 | 确定性检查 | 可复核产物 |
|---|---|---|
| 核对多篇文献 | 保留精确引用键、作者、年份和来源，隔离冲突记录 | 文献记录与输入文件名 |
| 组织相关工作 | 按五个维度生成分组，并核对正文比较句、分组、文献三者 | 分组标签、依据、成员、比较句 |
| 推导研究空白 | 检查引用是否出现在对应段落，并逐项比对局限定位与摘录 | 空白分类、推导理由、文献证据 |
| 核对贡献 | 比对声明与对齐表 ID，回查方法、实验和结果证据 | 独立贡献、证据定位、范围 |

同一输入可重现分组和索引。合成自测对合格稿及单项破坏稿运行相同审计，验证各项检查能否发现指定错误。

## CLI（合成示例）

依赖 Python 3.8 或更新版本，只用标准库，离线运行。从本 Skill 目录执行以下命令。示例输入和结果均为合成数据。

```sh
python scripts/lit_matrix_builder.py --case examples/case.json --literature examples/literature.json --manuscript examples/manuscript_facts.json --output work/index.json
python scripts/verify_intro_rw.py --case examples/case.json --index work/index.json --result examples/example_result.json --output work/audit.json
python examples/run_selftest.py
```

第一条命令生成带 `status`、`issues`、`literature`、`groups`、`evidence` 的索引。两种材料参数均可重复传入。第二条命令返回四个门禁的错误列表及通过状态。退出码 0 表示审计通过，1 表示至少一项检查失败或输入不可读。省略 `--output` 时打印 JSON。Harbor 运行时按 [SKILL.md](SKILL.md) 的挂载路径寻找输入与脚本，把交付文件写到指定输出目录。

示例审计的最小摘录如下。完整引言、相关工作与证据链见 [example_result.json](examples/example_result.json)。

```json
{"status":"success","passed":true,"cited_keys":["Aster2022","Reed2024"]}
```

## 输入材料

- **文献 JSON** 使用记录数组或 `{"records":[...]}`、`{"notes":[...]}`。每条提供 `cite_key`、`authors`（全名数组或用 ` and ` 连接的字符串）、`year`、`venue` 或 `source`，并尽量填 `title`。可用 `problem`、`method`、`dataset`、`metric` 的字符串或数组标注分组维度。共同标签应在核对原文后统一，使同一维度中的记录可以比较。每项 `limitations` 填 `id`、`locator`、`excerpt`。可选 `topic` 用于把有不同摘录的同类局限放在一组。
- **BibTeX** 提供普通字段字面值的 `.bib` 或 `.bibtex`，支持引号、嵌套花括号及数字年份。先展开宏和拼接表达式。元数据可通过同键的 JSON 或 Markdown 笔记补充。相同键的每个非空字段须一致，冲突键会从索引中移除。可将常见作者姓氏歧义改为键式引用后审计。
- **文献 Markdown 笔记** 每篇使用 `## CiteKey`，下面按照 JSON 同名字段写成 `- authors: Name One and Name Two` 等键值项。每条局限单独用 `- limitation: L1 | Section 4, para. 2 | 原文摘录`。自由笔记先整理为此结构，保留出处。
- **手稿材料** 优先用 `{"facts":[...]}`。记录填 `evidence_id`、`kind`（`method`、`experiment`、`result`、`figure`、`table`）、`locator`、`excerpt`。手稿 Markdown 或文本也可直接输入。索引器从方法、实验、结果标题及明确的图表题注提取带行号的候选片段。脱离标题的复杂表格、原始 PDF 或扫描图像需在人工或可用阅读工具核对后转成事实 JSON，并保留原始页码、图表位置等定位。当只有截取片段时，将原文件定位写进 `locator`。
- **内联输入** 可将同格式文献写在 `case.json` 的 `literature`、`literature_records` 或 `references` 中，将手稿事实写在 `manuscript` 或 `manuscript_evidence` 中。任务指定的附件依照实际内容，用 CLI 显式传入。
- **来源标识** 默认使用文件名。同一类输入中文件名重名时，索引按参数顺序加编号，例如 `2:draft.md`。对齐记录使用索引中的来源标识。同一个手稿证据 ID 在多条记录出现时，即使其中一条定位缺失，也视为歧义。

## 结果与审计字段

| 字段 | 审计规则 |
|---|---|
| `case_id`、`output_contract` | 与输入逐值相同。支持必需字段列表、`required`、`required_fields`、`fields`、`properties` 及简明的字段到类型映射。识别基本类型、嵌套对象必需字段、数组元素、`const` 和 `enum`。额外的格式、文件或限制以实际任务契约为准，由 Agent 核对。 |
| `introduction`、`related_work` | 字符串正文。审计开头套话以及正文引用。优先使用 Pandoc `[@X; @Y]` 或 TeX `\cite{X,Y}`。支持常见作者年份格式和 `[1, 3–5]` 形式的数字引用，后者用 `reference_order` 给出从 1 开始的顺序。 |
| `comparisons` | 每行有 `claim`、`group_ids`、`cite_keys`。成功稿至少有一条可在相关工作正文中回查的比较句，且其中至少两篇已引用文献在对应矩阵组中。 |
| `research_gaps` | 每行有 `gap_id`、正文 `claim`、`reasoning`、`classification` 和 `support`。证据项填 `cite_key`、`limitation_id`、`locator`、`excerpt`。作者判断另填正文中的 `qualification`，缺少文献支持时 `support` 可为空。 |
| `contributions`、`contribution_alignment` | 贡献列明 `contribution_id`、引言中的 `claim` 和 `claim_type`（`method` 或 `empirical`）。对齐行使用相同 ID，写明 `scope`，在 `evidence` 内填写 `evidence_id`、`source`、`locator`、`excerpt`。 |
| `status`、`limitations` | `success`、`partial` 或 `indeterminate`。成功要求索引中没有未解决的输入问题。后两者提供非空的 `status_reason`、`handoff`，并在 `limitations` 中列出至少一项缺项。 |

审计以索引里的实际输入记录为准。严格引文覆盖优先用键式引用，逐个核对数字与作者年份引文的映射。对于上标编号、特殊期刊样式或带前缀的复杂姓氏，应生成同文键式审计副本并手动复核成稿。套话、比较和作者判断使用可解释的中英文本规则。提交前需要检查语言质量、比较维度、数据值、语义蕴含和贡献范围。

## 异常处理

- **文献库为空**时，保留手稿支持的内容。无可写内容时交付 `indeterminate`，其余交付 `partial`。相应字段保留空数组或空字符串。
- **书目存在而原文缺失**时，仅保留已知元数据。在缺少定位摘录时撤下相应的证据性空白，并记录待查章节。
- **手稿证据不全**时，收缩贡献至可回查的声明。对缺实验结果的主张删除实证结论，在 `handoff` 指明需补的图表或记录。
- **目标版式未知**时，使用键式标记并说明待确认的期刊格式。按任务提供的语言撰写正文，源证据按原语言摘录。
- **空白证据不足**时，缩小范围、标注作者待检验判断或省略空白。成功状态要求有依据的空白和对齐的贡献。

`GITHUB_URL.txt` 当前保存题目指定的公开链接占位符。
