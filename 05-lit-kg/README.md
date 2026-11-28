# 阅读15｜文献知识图谱构建

赛题 `product-arena-10-760d1a0b`。Python 3.10+ 即可运行，依赖仅为标准库。XML 由 `xml.etree.ElementTree` 解析。本地自测使用虚构陶瓷片语料。

## 输入与溯源

- `corpus-manifest.json` 建立逐篇元数据字典，支持来源列表、来源映射、主副篇对象及嵌套元数据。论文专属 JSON 和出版 XML 在已确认的论文范围内补齐元数据。根 DOI、标题、作者只能用在确认属于该篇的独立材料中。汇总文件优先使用显式来源字段或来源分组。无来源标记时，段落 ID 和文本必须共同匹配唯一已有论文。无法归属的段落、冲突身份和缺失的声明附件进入索引问题。
- 段落键为 `(source_id, paragraph_id)`。两篇可以复用同一 ID。不同格式的内容保存在同一段落的 `renditions` 中，引用匹配返回命中的相对文件路径。修订包原两篇的 `location_type` 为 `jats_paragraph_id`，`page_number` 为 `null`。通用文本使用 `text_paragraph`，在输入缺原生 ID 时按文件和段落顺序生成索引。
- `formula_checks` 比较同一个副篇段落的行内公式、JATS 上下标及相邻文字，兼容常见单字符 TeX 上下标、Unicode 数字上下标与 MathML 结构。XML 段落缺原生 ID 时，只有同篇线性文本存在唯一对应的 JATS ID 才挂接 XML 版本。复杂 TeX 等价变换需要人工核对。引用多版本段落中仅见于 XML 的文字时，须填写对应的 `file`。JATS 图注和表注的引文分别带 `figure_caption` 和 `table_caption` 证据范围。
- 缺失论文、文本、许可或可核验的锚点会记录到 `ingestion_issues`。有文本时继续处理可核验范围；轻量索引不解析 PDF，也不从图像、附件引用或临床／实验数据描述推断未报告数值。若只有 PDF 或扫描件，需要先获得具备可验证定位的文本提取；无正文时仍能执行并返回空查询。依赖缺失或未决错误可交付 `partial` 或 `indeterminable`，并指明可接管的位置。

## 草稿字段

所有列表均可从空列表开始。完整草稿见 [合成示例草稿](examples/example_draft.json)。

| 字段 | 写法 |
|---|---|
| `nodes` | 每条含唯一稳定 `id`、`label`、`type`、`scope`（`concept`、`instance`、`unknown`）、段落证据，可加 `aliases` 列表。概念对齐支持 `concept`、`method`、`material`、`metric`、`model_family`、`task` 类型。 |
| `edges` | 每条含 `id`、同篇节点 ID `subject` 和 `object`、`relation`、段落证据、`polarity`（`affirmed`、`negated`、`uncertain`）、`context`。为可比陈述填写 `population_or_system`、`conditions`、`outcome`，保留其他实质限定。可选 `reported_value` 含短引中连续出现的 `value` 和 `unit`，以及统计量 `statistic`，均为字符串。 |
| 段落证据 | 填 `source_id`、`paragraph_id`、`quote`，可加 `file` 限定具体版本。原文短引按空白折叠后逐字匹配。脚本补全位置类型、空页码和命中的文件。 |
| `alignment_proposals` | 每条提供 `members` 两个节点 ID、`reason`、`basis`、两条分别来自不同论文的段落证据 `evidence`。`shared_identifier` 为共同使用且出现在两处短引的有命名空间标识符。`equivalent_definition` 提供 `shared_definition`，两篇短引都应含实体名称或别名以及共享定义文字。定义表达不同且无法证实等价时保留分离理由。 |
| `separation_proposals` | 每条提供 `members` 两个不同节点 ID 和 `reason`；输出附两个独立的节点证据，用于记录独立对象、同名异义或明确冲突。 |
| `gaps` | 每条含 `id`、`reason`、`kind`（`unreported`、`source_conflict`、`incomparable`、`uncertain`、`missing_input`），尽量限定来源并附段落证据；没有对应原文时可说明缺失输入。 |
| `queries` | 至少 3 个不同查询，每条含 `id` 和 `op`。实体通过 ID、标签或别名精确匹配。可用 `entity`、`relation`、`source_ids` 过滤。省略列表时运行关系、跨篇对比、矛盾检测三个默认查询。 |
| `contract_fields` | 按 `case.json` 和任务填写额外顶层结果字段，不能覆盖生成字段。脚本保留原始 `output_contract` 并检查常见必填字段列表和 schema 的顶层 `required`。`audit` 命令检查 `required_files`、`files` 或 `artifacts` 显式声明的文件路径。Agent 还须核查任务正文中的交付要求、文件内容和字段语义。 |
| `run_status` | 可写 `status`、`reasons` 列表及 `handover`。脚本为未决校勘、缺失和图谱不完整的情况补充原因，空图谱标为 `indeterminable`。 |

`merged_aliases` 记录已批准的跨篇概念对齐和两条证据。节点、边和各自证据仍保留独立 ID。候选中只有名字相同、范围为实例或未知、类型不兼容、或缺乏双来源支持的，登记在 `non_merge_decisions`。显式分离决定优先。同篇多格式统一进文档索引，不能作为跨篇证据。

| 操作 | 返回内容 |
|---|---|
| `entity` | 指定实体、直接对齐概念及相关邻域。 |
| `relation` | 所选关系和端点，可过滤指定关系、来源或实体。 |
| `compare` | 按来源分组的子图节点与边，显示被纳入的直接概念对齐和已知分离理由。 |
| `contradiction` | 搜索同一关系、端点和完整可比上下文的正反陈述，或单位和统计量一致的不同明确报告值。上下文缺失或不同时保留候选证据并标明不可判断。不同数值需结合论文语境复核。 |

脚本逐条回查实体与边的来源、段落和连贯短引，检查每篇元数据与原始输入的隔离结果，并重跑查询以验证子图、证据及空结果。短引匹配可验证文本存在，关系语义、作者的限定条件和数值指代仍需根据原文判断。

## 本地示例

从题目目录运行以下命令。生成文件位于示例运行目录 `work/`，打包时仅使用交付文件。合成样例标有 `example: true`，其中出版 XML 原样保存在 `examples/secondary_publisher_xml.txt`，由 `make_fixture.py` 物化到工作目录以兼容 Skill 打包规范。

```bash
python examples/make_fixture.py work/inputs
python scripts/ingest_corpus.py --input-dir work/inputs --output work/corpus-index.json
python scripts/kg_query_and_audit.py build --corpus work/corpus-index.json --draft examples/example_draft.json --output work/result.json
python scripts/kg_query_and_audit.py audit --input-dir work/inputs --result work/result.json
python examples/run_selftest.py
```

示例审计输出为：

```json
{"status":"pass","sources":2,"nodes":7,"edges":6,"queries":4}
```

[合成示例结果](examples/example_result.json) 包含两篇对漫反射光谱的可证对齐、同名 Standard Cycle 的分离记录、主篇同一条件下的正反两条陈述，以及空查询。副篇线性化丢失行内公式和上下标，故运行状态为 `partial`，审计确认结果忠实保留该限制。

增量追加时，将原语料和新增资料放到同一个输入目录重建索引。修订包中的新增附件用案例或清单声明其相对路径。草稿提供新增节点、边、对齐记录与证据边界。用 `build --previous work/result.json` 搭配新的索引和输出路径。旧图必须属于同一案例并能在当前语料重新定位。已有 ID 的相同记录可重放，冲突修订需新 ID 或从原文重建。查询定义可沿用或替换，结果始终重新计算。
