---
name: lit-knowledge-graph
description: >-
  从多篇学术文献抽取实体、关系及限定条件，保守对齐跨篇概念，以 JATS 原生段落 ID 和短引回溯证据，执行图谱查询并按新增语料增量更新。适用于单篇或多篇文献的证据图谱、来源对比和矛盾核查。单纯翻译、摘要、文献检索或脱离文献的事实问答不触发。
---

# 文献知识图谱

## 工作流

1. **先读真实输入。** 先读 `/input/case.json`、输入目录的 `task.md` 及实际附件。以任务和 `output_contract` 确定主输出、查询目标、附加字段和文件。优先适配 `corpus-manifest.json`、`material.json`、`primary-material.json`、`secondary-material.json`、`secondary-publisher.xml`。通用单篇或多篇 JSON、Markdown 和纯文本也可索引。见 [README](README.md) 的草稿字段说明。
2. **建立逐篇索引。** 将 Harbor 的 `/app/work` 作为工作目录。运行下方索引命令，打开索引中的 `documents`、`paragraphs`、`formula_checks` 和 `issues`，并回读所用原文段落。清单提供独立文档身份和许可，专属正文分别归属对应论文，汇总索引依来源绑定。若存在 `secondary-publisher.xml`，逐项核对线性文本的行内公式、上下标和相邻文字，保留校勘差异。采用 XML 校勘值时，引用含该值的 XML 段落 renditions，并标明 `file`。
3. **抽取并尽早保存草稿。** 每篇至少覆盖任务相关的关键实体、实验对象、方法、主要结果、限定条件和明确的冲突或未报告项。逐篇写入草稿，由 Python 校验并生成结果。局部证据用最短的连续原文引文，保留适用人群或系统、前提、指标、单位、关系方向、否定和不确定语气。把相互矛盾的原文分别存成边，区分不同条件和真实冲突。跨篇比较仍从各自证据回溯。预留时间修复审计错误并复跑。Harbor 预算为 64 次模型请求、900 秒、单次回复最多 16384 tokens。
4. **对齐并执行查询。** 为可合并概念提供双来源证据和理由，为同名但独立的对象、歧义用词或冲突身份记录分离依据。按任务从实体邻域、关系、跨篇对比和矛盾检测选择至少 3 个不同的实际可执行查询。每个结果含子图、证据和 `indeterminable`，空结果也须如实输出。增量任务保持已有 ID，先索引历史和新增资料，使用 `--previous` 追加，重新执行查询并审计。
5. **交付主结果、证据与边界、运行状态。** 按原样保留真实 `case_id` 和 `output_contract`，补齐任务声明的结果字段和附加文件。`result.json` 写入 `/app/output`，含两篇各自来源、实体和边，审计后的对齐决定与查询结果，未报告和冲突记录，以及状态、原因和人工接管位置。缺失、损坏、PDF 无可验证文本层时，用已核对部分继续，将状态标为 `partial` 或 `indeterminable`；缺失原始契约而无法生成合规结果时保存可核验的中间索引并说明缺项。

## 硬约束

- 每篇论文保留自己的 `source_id`、DOI、标题、作者、许可和可用的来源哈希。严禁将汇总根 `DOI`、`title`、`authors` 或主篇其他元数据套用到第二篇。无法确认的字段置空并记录。
- 修订包的证据位置为 JATS 原生 `paragraph_id`，使用 `location_type="jats_paragraph_id"` 和 `page_number=null`。严禁把自建页面 1 或其他索引页称作原 PDF 页码。每个实体和每条边必须独立提供 `source_id`、`paragraph_id` 与原文短引 `quote`，边的两端使用该篇各自的实体提及 ID。
- 图谱必须保留两篇论文各自的节点、关系和来源。通用方法或材料术语相同不能证明同一样品、模型实例、数据集或实验条件；同一篇的 JSON 和 XML 不算跨篇证据。仅在双来源共同标识或共同定义得到明确支撑时对齐概念。对齐保留所有提及和边，避免将 A–B、B–C 自动推成 A–C。用 `non_merge_decisions` 保留独立对象、歧义和身份冲突。
- 未提供图像像素、补充附件、底层临床或实验数据时，严禁补推未报告数值。图注有明确文字时可引用图注并限定证据范围，不能用图号猜测图中内容。保留未报告项、源内冲突、不同实验条件及证据不足的边界。
- 至少 3 个查询必须由脚本执行并输出可回放的结果。矛盾检测需要同一关系和可比上下文，缺少范围、条件或指标时将该对陈述列为无法判断，勿据此宣布论文相互证实或冲突。

## Harbor 调用

从 `/app/work` 运行。运行时仅需 Python 3.10+ 标准库。

```bash
python ../../skills/weekly-skill/scripts/ingest_corpus.py --input-dir ../../input --output corpus-index.json
# 阅读索引和原文后，按照 README 写 graph-draft.json。
python ../../skills/weekly-skill/scripts/kg_query_and_audit.py build --corpus corpus-index.json --draft graph-draft.json --output ../output/result.json
python ../../skills/weekly-skill/scripts/kg_query_and_audit.py audit --input-dir ../../input --result ../output/result.json
```

审计失败时根据报错回读对应来源、段落或契约字段，再修改草稿并重跑。脚本不可用时保留能手工核验的原文索引和部分结果，并如实标明查询或审计未完成。
