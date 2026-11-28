# 写作04｜参考文献与引用管理

Challenge ID `product-arena-03-429cc14d`。入口为 [SKILL.md](SKILL.md)。两个脚本使用 Python 3.10+ 标准库，文献导入、去重、样式转换、稿件同步与契约检查均可离线运行。

| 环节 | 可复核的产物 |
| --- | --- |
| 文献导入与归并 | `merged_records` 给出键、原始别名、来源文件和记录号、归并条件、字段差异和缺口。`ambiguous_candidates` 保留同名、近题、版本和导出元数据冲突。 |
| 引用同步 | 按全文首次出现确定编号，重建参考文献表。审计记录每处引文的行列、来源键、输出片段及字符偏移，报告未匹配行、孤立引用、跳号、重复和错挂候选。 |
| 逐句证据 | 由 Agent 确认论断与来源，并保存双向定位、核查依据和未覆盖范围。`contract` 校验实际案件的标识和字段结构。 |

## 调用示例

以下为合成示例。命令从本目录运行，输出目录可以已有。Windows 可用 PowerShell 的 `New-Item -ItemType Directory -Force out` 建目录。

```bash
mkdir -p out
python -B scripts/ref_parser_converter.py examples/library.bib examples/library_ris.txt --output out/library.json --style bibtex --export out/library.bib
python -B scripts/sync_and_verify_citations.py sync examples/manuscript.md --library out/library.json --style gbt --audit-only --audit out/before.json
python -B scripts/sync_and_verify_citations.py sync examples/manuscript.md --library out/library.json --plan examples/edit_plan.json --prune-unused --style gbt --output out/revised.md --bibliography out/references.txt --audit out/audit.json
python -B scripts/sync_and_verify_citations.py contract examples/case.json examples/example_result.json --output out/contract.json
python examples/run_selftest.py
```

示例从 BibTeX 和 RIS（为兼容 Skill 打包规范，RIS 记录保存在 `examples/library_ris.txt`）读取 5 条记录，依据共享 DOI 将中英文导出条目归并为同一记录，保留同名首作者的 2022 年会议论文。修改计划在反射校正句插入引文，删去无关的样架引文。正文、图注、表格和附录最终指向相同的编号，原 `[5]` 变为 `[1]`，原 `[2]` 仍为 `[2]`。结果为 `partial`，来源摘录缺少原图，且会议论文与期刊论文的版本关系待核实。可对照 [合成输入](examples/case.json)、[源码摘录](examples/source_excerpts.md) 与 [示例结果](examples/example_result.json)。

## 输入、输出与映射

- **文献库**支持 BibTeX 的嵌套字段、字符串、自定义宏与一级 `crossref`，RIS 与 EndNote tagged，CNKI 常见 NoteExpress 字段、RefWorks 标签及单行 GB/T 题录文本，JSON 数组、带 `records`／`references`／`items` 的对象和常见 CSL 字段。旧库字符编码支持 UTF-8、带 BOM 的 UTF-16 及 GB18030。保守归并需要归一化 DOI 或完整的 ISSN、页码、年份、首作者、题名组合，并检查作者、载体、年份与版本冲突。DOI、ISSN 和页码保留在结构化库中。
- **稿件**接受 UTF-8 Markdown 或纯文本。参考文献表用独立的 `参考文献`、`References` 等标题标记。引用支持方括号单号、列表与范围，作者–年份引用和常见 LaTeX 引用命令。原生 `.tex` 使用 `--style bibtex --bibliography out/refs.bib` 并检查原有资源指令与输出文件名是否对应。手写 `thebibliography` 支持审计模式。Markdown 与纯文本的 `bibtex` 模式生成供迁移的键和题录文本。
- **制式**有 `gbt`（GB/T 7714—2015 顺序编码）、`gbt-author-year`（GB/T 7714—2015 著者–出版年）、`apa`（APA 7，斜体用 Markdown）和 `bibtex`。脚本根据现有字段排常见期刊、会议论文、图书、学位论文和网站。交付前应按目的期刊检查译题、专名大小写、中文作者排序和专用条款。中文按 Unicode 顺序作离线排序，遇到明确要求拼音时用附件或可核验数据复核。缺字段用明确占位或 APA 约定的 `n.d.`，并在审计中保留缺口。缺 DOI 保持缺失。版本和访问日期按原值输出。
- **修改计划**可含 `edits`（`old`／`new` 字符串数组）、`numbers`（旧编号到文献键）、`author_year`（如 `"Lee, 2021b"` 到文献键）。每个 `old` 必须在原稿唯一且全体互不重叠。编号可从稿件中的参考文献表、结构化库的 `original_numbers` 或计划取得。使用修订前相同版本的稿件作对照。默认保留原文末表中尚未引用的条目。通过 `--prune-unused` 按任务删除。
- **契约**以案件提供的 `output_contract` 为准。检查必填字段名数组、字段映射或常用 JSON Schema 结构，支持 `required`、`properties`、`type`、`items`、`enum`、`const`、`additionalProperties`、`minItems` 及 `minLength`。其他验证关键词列入 `unverified_keywords`，须按契约另行核对。脚本检查结构和标识，Agent 检查产物是否存在、内容与证据是否一致。

## 异常处理

| 情况 | 行为与接手位置 |
| --- | --- |
| 空库、损坏或不支持的库 | 已识别的条目仍可导出，具体文件和错误写入解析报告。无可用记录时为 `unable_to_determine`。 |
| 缺元数据，DOI 无效或与链接冲突 | 字段缺口与异常原值留在归并报告。补全必须引用来源。 |
| 同名作者、同题异版或多个归并候选 | 分别保留原条目和候选理由。用出版记录、明确版本关系及来源段落判定。 |
| 未知引文或映射冲突、参考文献编号重复、文末条目无法归属 | 审计输出具体位置，保留原稿。补全标题、年份、标识或映射后重跑。 |
| 仅能读取题录、扫描件无文本层或稿件只提供局部 | 保留可确认的元数据和定位；来源证据缺失的句子标为 `unverified`。PDF、DOCX、EndNote 二进制库与复杂 TeX 工程需要可用的提取、导出或排版工具，转换后核对图表、上下标与交叉引用。 |
| 缺少 Python 或只取得部分材料 | 逐句记录可核对的支撑、元数据与插删位置，在 `result.json` 写明状态、原因和待检查项目。 |

CLI 返回 `0` 表示本次调用有可用结果。结果可能仍带 `partial`。无可用输入、同步遇阻或契约不通过时返回 `2`，保留已明确的审计信息；核对状态和 `synchronized` 后再使用产物。对无引用的非空稿件，检查本身可以完成，`synchronized` 为 false。

格式参考见 [GB/T 7714—2015 国家标准条目](https://openstd.samr.gov.cn/bzgk/std/newGbInfo?hcno=7FA63E9BBA56E60471AEDAEBDE44B14C)、[GB/T 7714—2015 标准文本](https://jwc.dlmu.edu.cn/virtual_attach_file.vsb?afc=rUmQIVn7CZMm7PM5RMfUN-bnRTfLz9C8ozl4oln2MlrRnmv0gihFp2hmCIa0LkyiL1yYL1yYMzU4nmQ2LzNaLRNsM8lZLm7iUm-iL7W7NmfOzRVozT7gubKF9BKK_8xDH6HsAg4_DE8e1hXzDs_xsv-049GJgEl0DD_gJ8Jgo4O4l4Ujj-FzF_u1oRriT020lV3nCCk64ncHsM0ZpSg4) 和 [APA Style 参考文献示例](https://apastyle.apa.org/style-grammar-guidelines/references/examples)。
