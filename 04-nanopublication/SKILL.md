---
name: lit-nanopublication
description: >-
  将科研结论拆解为可独立判真的原子断言，绑定最小充分证据和精确源文位置，区分直接证据与间接推断，追溯论文、作者、版本及数据源，并导出和校验四图 Nanopublication（TriG、JSON-LD、Turtle 或结构化 JSON）。用于文献结论抽取、跨图表取证和可复用科研断言交付。单纯摘要、翻译、通用知识图谱和不要求断言级来源链的任务不触发。
---

# 阅读14｜Nanopublication

## Step 0 · 对齐输入和输出契约

1. 先读 `/input/case.json`、`task.md` 和实际附件，包括正文、表格、图注、公式及可用补充材料。从 case 和任务中确认 `case_id`、`output_contract`、要求的条数或主题、字段和格式（JSON-LD、TriG、Turtle、结构化 JSON）。来源清单以输入为准。记录文件名、版本与可定位的页码或标签。
2. 将可读原文按页、段、图表元素或公式制成 UTF-8 证据清单。保留上下文、表头、单位与行列标签。双栏 PDF 需核对阅读顺序，图片表格需核对单元格与表头的对应关系。纯文本可以按行取证。证据清单与字段约定见 [README.md](README.md)。
3. 逐一确认输入可读性。遇到扫描 PDF，检查容器是否有 PDF 提取工具。文本层为空时，可尝试已有 OCR 或图像读取工具，并与页图核对。把可核实的转写记为证据，把无法核实的字符、缺失图表或来源不可达记入 `boundaries`。及早在 `/app/output` 保存含 `case_id` 和真实当前状态的 `result.json`。

## Step 1 · 拆断言并绑定证据

- 一条断言表达一个可独立判真假的命题。分别整理主体、受控关系、客体和 `qualifiers`。保留样本、数据划分、实验条件、比较对象、单位、时间窗、效应方向、否定与显著性限定。并列出现的两个结论拆开处理。单一比较命题保留双方。
- 每条先选可逐字回溯的最小充分片段。定位到文件及 PDF 页码，并在可用时补段落、图号与面板、表号与行列、或公式编号。跨图表用 `additional_evidence` 分别记录每段及其位置。表格数值同时保留确定其对象、单位与条件所需的表头或图注。
- 原文明确报告的命题使用 `direct_evidence`。直接证据使用源词作为主体与客体，或用 `assertion.evidence_terms` 记录译名、缩写对应的源文字面词。保留限定条件中的术语及量值。基于多段材料计算或归纳的结论使用 `indirect_inference`，在 `inference_basis` 写出前提、推理或计算、适用范围和未验证之处。相关性只支持相关结论。
- 为每条填写 `confidence_basis`，说明证据何以支持此命题并指出重要限制。存在冲突时检查口径、样本、条件与版本。只保留有据且措辞与证据相符的命题，在 `boundaries` 记录冲突、缺证或未报告项。

## Step 2 · 建立四图并导出

填入主证据所属的论文、作者、年份、版本、数据源与来源标识符。无法确认的源元数据填 `null` 并在 `boundaries` 逐项写明字段名及原因。论文至少应有可从输入确认的题名或文档标签。跨附件时为每个附件使用独立的 `source_id`，导出会对附加来源单独建节点。由脚本生成稳定标识符。四图分别承载：

- **Head** 通过 Nanopublication 词汇连接 Assertion、Provenance 和 PublicationInfo。
- **Assertion** 记录主体、关系、客体、极性和限定条件。
- **Provenance** 将断言连到来源论文和证据片段，保留证据类型、定位、来源元数据、置信度与推断依据。
- **PublicationInfo** 记录 Nanopublication 自身的标识符、摘要算法、导出约定与来源。

在 Harbor 工作目录 `/app/work` 用相对路径调用脚本。以下为 TriG 与 JSON-LD 同时要求时的调用示例，`claims.json` 和 `source.json` 由实际输入生成。仅需结构化 JSON 时用 `--formats json`，需要 Turtle 时加入 `turtle`。如已直接核对源页面但文本清单不可用，可省略 `--source`，在结果里标明核对方法与未做脚本回溯的限制。

```sh
python ../../skills/weekly-skill/scripts/nanopub_builder.py claims.json --source source.json --out-dir ../output --formats trig jsonld
```

把生成的 `nanopubs.json` 记录写入 `/app/output/result.json` 的契约字段。遵守实际 case 的字段名和类型，保留主结果、`case_id`、证据与边界、运行状态。约定 `status` 为 `success`、`partial` 或 `unable`，`boundaries` 为文本数组，`artifacts` 将格式映射到输出目录内的相对文件名。契约指定交付文件名时，将构建器产物改为对应名称并同步 `artifacts`。部分完成时只交付已核实记录，并提供 `reason`、缺失范围和可人工接管的位置。无可核实断言时交付空数组、`unable` 和原因，若契约仍要求 RDF 文件则导出空数据集。

## Step 3 · 校验和收尾

```sh
python ../../skills/weekly-skill/scripts/verify_nanopub.py --case ../../input/case.json --result ../output/result.json --source source.json
```

校验必填字段、标识符、源位置与文本回溯、可识别的断言与证据冲突、RDF 语法与图内容、`case_id` 和契约覆盖。若契约将记录放在其他字段，使用 `--records-field`。审查所有告警，并回看原文以核对原子性、证据充分性、来源元数据、限定条件和推断。确认输出文件实际存在且与 `result.json` 同步。

脚本依赖 Python 3.9+ 标准库。可用 `python -c "import rdflib"` 检测可选解析器，使用 `--rdflib` 复核 RDF。缺少该库时标准库校验照常运行。脚本报错时定位具体记录或文件，修复后重建与复验。若无法复验，保留真实的部分结果或无法完成状态，并指出可接管的源材料与出错步骤。
