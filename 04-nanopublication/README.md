# 阅读14｜Nanopublication

从可定位的论文证据构建独立可核验的科研断言。相同规范化记录生成相同的 URI 和四图。校验器复算摘要并将导出的 RDF 三元组与结构化记录逐图核对。20 条脱敏合成样例覆盖 16 个受控关系、双语证据、否定、数值、跨图表推断及换行规范化回溯。

## 本地调用示例

从本题目录运行以下命令。样例论文、作者、台账及数值均为合成内容。

```sh
python scripts/nanopub_builder.py examples/sample_nanopubs_20.json --source examples/synthetic_source.json --out-dir work --formats jsonld trig turtle
python scripts/verify_nanopub.py --records work/nanopubs.json --source examples/synthetic_source.json --jsonld work/nanopubs.jsonld --trig work/nanopubs.trig --turtle work/nanopubs.ttl
python examples/run_selftest.py
```

参考 TriG 快照在包内保存为 `examples/sample_nanopubs_20_trig.txt` 以兼容 Skill 打包规范；`run_selftest.py` 会在临时目录中物化 `sample_nanopubs_20.trig` 并完成 `--case examples/case.json --result examples/example_result.json` 的契约核验。示例校验摘要如下。20 条断言含 21 个证据片段。

```json
{"valid":true,"nanopubs":20,"exports_checked":["json","trig"],"source_matches":{"exact":20,"normalized":1},"warnings":[],"case_id":"example-synthetic-nanopub-20","status":"success"}
```

## 可复用记录格式

构建器接受 JSON 数组或含 `nanopubs` 数组的对象。构建总会保存 `nanopubs.json`，并按 `--formats` 生成其他文件。可直接把 `examples/sample_nanopubs_20.json` 中首条记录作为字段示例。

| 字段 | 约定 |
| --- | --- |
| `assertion` | 含文本 `subject`、`relation`、`object` 和 `qualifiers` 文本数组。无已知适用条件时用空数组。`polarity` 缺省为 `affirmed`，否定用 `negated`。可选 `evidence_terms` 用 `subject`、`object` 或 `relation` 指定证据中的字面词。 |
| `evidence_snippet` / `evidence_location` | UTF-8 原文片段及可验证的位置对象。位置含 `source_id`，并至少含页、段、图、表、公式、行区间或字符区间之一。可附 `section`、`row`、`column`、`panel`。 |
| `additional_evidence` | 可选数组，每项有独立的 `evidence_snippet` 和 `evidence_location`。跨图、跨表或跨段分别定位。 |
| `evidence_type` / `inference_basis` | 类型取 `direct_evidence` 或 `indirect_inference`。间接推断必填 `inference_basis`。 |
| `provenance` | 含 `paper`、`authors`、`year`、`version`、`data_source`、`paper_identifier`。作者数组按原文顺序。年份为整数。其他已知字段为文本。题名可用输入文件可核实的标签；其余未公开或未报告字段填 `null` 并说明。 |
| `confidence_basis` / `identifier` | 前者记录证据支持与边界。后者由构建器对不含 `identifier` 的规范化 JSON 计算 SHA-256，并以 `urn:nanopub:sha256:` 为前缀。字段次序不影响摘要，数组顺序及内容修改会影响摘要。该标识符采用 Trusty-style 内容寻址，由本工具复算，正式 Trusty URI 的 RA 模块与签名另有规范。 |

`provenance` 描述主证据的来源。其他附件的证据按独立的 `source_id` 关联到各自的 RDF 来源节点。对填为 `null` 的元数据，在 `boundaries` 使用字段名或对应中文名称逐项说明。

受控键为 `increases`、`decreases`、`no_significant_difference`、`associated_with`、`causes`、`outperforms`、`has_value`、`has_property`、`uses`、`predicts`、`inhibits`、`activates`、`compares`、`reports`、`is_a`、`part_of`。构建器还接受 [脚本词表](scripts/nanopub_records.py) 中的中英文变体。只有含义等价时选用映射，超出词表时可用 `reports` 并在客体中保留原文报告的原子命题，或在边界说明词汇缺口。

### 证据清单

优先使用 `--source source.json`。清单字段为 `status` 和 `segments`，每个片段含 `location` 和原始 `text`。不同附件使用不同 `source_id`。位置按给出的所有坐标筛选。相同引文在同一位置重复出现时，补充更精确的坐标或字符区间。行号从 1 起且包含结尾行。字符区间按片段内 Unicode 码位计数，从 0 起且右端不含。直接输入 UTF-8 文本时，使用 `--source-id` 指定标识符（默认文件名），并使用行范围或字符区间。

回溯先按原始文本匹配，再允许 NFC 和空白归一化。数值、百分号、否定、大小写和内容字符在源文回溯时保留。证据清单宜从原文提取并独立核对，尤其是人工转写的图表。对于表中的独立值，附上相关表头或图注并引用真实行列。

## 导出与核验

- TriG 和 JSON-LD 使用四个命名图与 Nanopublication Head 关系。限定或否定的命题通过 RDF 语句节点记录，避免无条件三元组引入更强结论。Turtle 通过标准 RDF 语句描述和 `ex:statement` 明确记录每条三元组的图归属。
- 标准库解析器严格检查本包导出格式。TriG/Turtle 接受 `@prefix`、全 IRI、简单前缀名、RDF 字符串、分隔符及关系简写 `a`，每条语句以点号结束。JSON-LD 使用全 IRI 和本地 `@graph`。任意第三方 RDF 文档可先转换为这个可比对的导出格式。
- 校验器拦截缺字段、伪造或错位引文、部分数字截断、明显的极性或方向冲突、缺图和被替换的 RDF 三元组。长断言、复合连词及无法直接确认的关系或条件产生人工复核告警。释义、比较方向、统计口径、因果与间接推断仍需结合上下文审查。
- `--case ... --result ...` 校验 `case_id`、契约字段与声明的格式或文件。契约可用字段数组、`required_fields`、`fields`、直接字段映射，或 JSON Schema 结构子集（`type`、`required`、`properties`、`items`、`enum`、`const`、`minItems`、`maxItems`、`minLength`、`additionalProperties`）。`required_artifacts` 指定相对文件名。契约有脚本未覆盖的约束时，需逐项对照实际任务。用 `--records-field path.to.field` 指定记录数组位置。RDF 交付件可由 `result.artifacts` 指定，也可用 `--trig`、`--jsonld` 和 `--turtle` 显式核验。结果模式下，所有交付件须位于结果文件所在目录内。

## 依赖与异常处理

需要 Python 3.9+，运行无需安装依赖。已有 `rdflib` 时可用 `--rdflib` 进行独立解析。缺少该库时会报告并继续标准库校验。

- 部分页面缺失或难辨时，源清单设置 `status: partial`，保留已核对片段，并填写 `reason`。结果填写 `status: partial`、`reason`、`boundaries`，注明人工接管页码或文件。
- 扫描件无可核实文本、来源不可达或原文无支持时，源清单可设置 `status: unreadable`、`segments: []` 和 `reason`。若无可交付断言，结果记 `status: unable`、`nanopubs: []` 和原因。格式仍为必交时，构建器可由空数组生成空 RDF 数据集。
- 省略 `--source` 且有可交付断言时，在 `boundaries` 说明实际核对方法及未做脚本回溯的限制。校验报告也会提示回溯缺口。
- 调用失败时脚本返回非零退出码及诊断。尽量在补齐真实证据或定位后重试。脚本回溯能力取决于证据清单或原文文本的覆盖范围。

结构依据见 [Nanopublication Guidelines](https://nanopub.net/docs/guidelines/)、[W3C JSON-LD 1.1](https://www.w3.org/TR/json-ld11/)、[W3C RDF 1.1 TriG](https://www.w3.org/TR/trig/) 与 [W3C RDF 1.1 Turtle](https://www.w3.org/TR/turtle/)。
