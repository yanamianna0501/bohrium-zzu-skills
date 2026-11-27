---
name: lit-structured-notes
description: >-
  按科研文献自身的章节骨架与论证顺序生成可回查的结构化总结。适用于阅读单篇论文、整理多篇可比对卡片、检索并去重知识点、将关键主张锚定到原文章节、段落、页码或图表的任务。支持 Markdown、TXT、JSON 和有可读文本的 PDF。不触发于仅需全文翻译、文档格式转换、引文格式化、写作润色或脱离给定原文的领域综述。
---

# 文献总结与结构化笔记

## Step 0 · 读取案例和原文

1. 先读 `/input/case.json`、案例随附的 `task.md` 和实际附件。记录原样的 `case_id`、`output_contract`、任务指定的交付文件，以及每篇文献的唯一标识、路径、版本与可读范围。材料缺失时记录具体缺项，禁止从领域标签推断论文内容。
2. Harbor 将 Skill 安装在 `/skills/weekly-skill`。在 `/app/work` 写证据索引与检查点，在 `/app/output` 写最终产物。控制在 900 秒、64 次模型请求，每次回复最多 16384 tokens。
3. 将 `SKILL` 设为安装目录。逐篇运行 `python "$SKILL/scripts/extract_paper_skeleton.py" "$SOURCE" --paper-id "$PAPER_ID" -o "$INDEX"`，附件路径和标识取自已读取的案例。Python 3.9+ 即可索引 Markdown、TXT 和 JSON。PDF 依次尝试 PyMuPDF、`pdftotext`、pypdf。检查输出的 `backend`、`status` 和 `issues`。脚本索引只是定位工具，具体事实、章标题、图表与公式仍须对照原文。
4. 将取自案例的 `paper_id` 用于索引与卡片。若案例以 `inputs` 列出 `paper_id` 和 `path`，校验命令会核对完整附件清单和附件的 SHA-256。索引经过原文核对的转换文本时加 `--original-source "$SOURCE"`，并在 `converted_source` 边界中交代转换和核对范围。

## Step 1 · 按原文顺序记笔记

- 沿真实的 `sections`、`parent_id` 与 `paragraphs` 阅读。保留标题原文、父子关系和论证顺序，逐节写具体要点。正文无标题时按原文段落顺序处理并注明。解析漏掉可见章节时，先按原文校正转换文本再重新建索引，保持 ID 可复查。
- 摘要、相关工作、作者方法、实验观察、讨论解释和未来工作各按原文归属表述。区分基线与新方法、样本单位与样本数、指标与估计值、条件与外推范围。保留方向、单位、对照以及原文的不确定性。
- 每条核心笔记写一项可独立核实的主张，提供 `statement`、`judgment_source`、`anchors`。优先写 `sec_id` + `para_id`，已知页码时附 `page`，有关已索引图表时附 `figure_id`。每个锚点附一段原语言短引 `quote`（最多 320 字符，能定位且足够说明主张）。页码以证据索引声明的来源为准。图表编号的提及只支持“文中提及”，图表结论要回查图题、表格数据或正文说明。
- 用 `machine_extracted` 标注原文直接支撑的事实和忠实复述。用 `needs_human_confirmation` 标注有原文锚点、但含跨节推断、术语歧义、公式恢复或有条件的跨篇解释的条目，并写 `review_reason`。完全无证据的位置在字段或 `boundaries` 中说明。

## Step 2 · 生成统一卡片与知识点索引

- 每篇保留本篇的章节笔记，再用同一组字段建立横向比较。字段为 `research_question`（研究问题）、`data_sample`（数据／样本）、`methods_conditions`（方法、对照与适用条件）、`main_findings`（主要发现）、`limitations`（局限与前提）。
- 字段状态为 `reported`、`not_reported`、`not_applicable` 或 `uncertain`。`reported` 引用有出处的 `machine_extracted` 笔记。其余状态写 `reason`。`not_reported` 另用 `reviewed_scope` 写明已查阅的可读范围。`not_reported` 和 `not_applicable` 省略 `note_ids` 或留空。不可读、语境冲突或需人工确认的用 `uncertain` 并写明缺口。同一笔记可被多个字段引用。
- 参考 `knowledge_slots`、`metric_sentences` 与 `term_hints` 回到原文找证据。核对同义词、译名及缩写的定义、分母和单位。可比知识点给成员笔记设置相同的比较维度 `aspect`，再在 `knowledge_points` 中按归一概念与维度归并，成员保留各自 `paper_id`、`note_id`。保留同指标的条件差异和相反结果。缩写冲突时用明确全称，指标定义或比较对象实质不同则各自记录。需要跨篇综合时，在该组写 `synthesis` 和 `comparison_basis`，组内引用至少两篇文献中支持该综合的笔记。

## Step 3 · 交付与核查

- **主结果**。先在 `/app/output/result.json` 保存含 `case_id`、契约要求字段、可用产物和诚实运行状态的检查点。按任务要求提供 Markdown 笔记、结构化卡片等。以 `output_contract` 和任务的文件命名、结构、类型为准。契约与默认卡片结构冲突时，保持 `result.json` 符合契约，将下述结构写在单独的 `notes.json`，校验时加 `--notes`。
- **证据与边界**。卡片保留 `paper_id`、有序 `sections`（`sec_id`、原文 `title`、`parent_id`、`status`、`note_ids` 或 `reason`）、五字段 `comparison_fields` 与 `notes`。章节状态为 `covered`、`not_applicable` 或 `uncertain`。全局保留 `knowledge_points` 与 `boundaries`。边界注明 `paper_id`、`reason`。对抽取器标记待复核的问题及 `no_explicit_headings`，填写对应的 `source_issue` 及 `page`（无页号时用 `null`）。手工发现未解决的证据缺口时，在边界标记 `requires_review: true`。保留缺失图表、公式、扫描页和未读取范围。
- **运行状态**。记录 `run_status.status`，使用 `success`、`partial`、`unable_to_determine` 或适用时的 `refused`。有已核实笔记和未解决缺口时用 `partial`，无可核实笔记时用 `unable_to_determine`。非成功状态须写 `reason` 与 `next_step`，注明人工可接管位置或可补充材料。每个指定附件保留卡片，即使无可读内容。无法取得附件时可对其声明路径运行抽取器获得缺失索引。拆分交付时以任务契约允许的形式在 `result.json` 报告同一状态。
- 每篇索引作为一次 `--skeleton` 参数，运行 `python "$SKILL/scripts/verify_notes.py" --case "$CASE" --result "$RESULT" --skeleton "$INDEX"`。按诊断修正字段、引文、遗漏章节、错页或重复分组，再重跑。脚本无法判断引文是否完整支持原意，提交前逐条对照对象、条件、数字、单位和外推范围。遇到脚本未覆盖的契约规则，按原始契约另行检查，并如实记录自动校验边界。

## 异常处理

- 扫描件或无文本层，优先核对可用的视觉页或可靠 OCR。将核对过的文本按页转成 JSON，再索引。模糊或不可读页保留缺口。加密或限制复制的文档请使用已授权的可读副本。
- 双栏或表格串行时先比对源布局。脚本报告重排或顺序疑点的页面优先人工核查。分不清列归属的数值、缺失图表及公式写入边界，供人工接管。
- 超长论文先索引目录及关键论证，逐章分批保存。如预算只允许读取 PDF 前 N 页，可用 `--max-pages N` 并报告未读范围。非中文论文可按任务语言总结，标题与短引保留原语言。

字段示例、输入形状和本地命令见 [README.md](README.md)。
