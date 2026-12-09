# 学术汇报内容组织 · challenge-20870c35

把已有科研材料组织为适合指定听众、目标与时长的可讲稿。主讲页逐页定时，备用区含实际分隔页、内容备页及问答页。起稿改编保留选中的原页、可编辑元素和母版。

## 本地运行

需要 Python 3.9+。安装 `python-pptx>=1.0,<2`、`Pillow>=10` 和可选的 `pypdf>=5`。将 LibreOffice 的 `soffice` 与 Poppler 的 `pdftoppm`、`pdftotext` 放在 PATH 中。Linux 可用 Fontconfig 的 `fc-list` 核对字体，本地 macOS 可从系统字体目录取得基本清单。完整路径已用 python-pptx 1.0.2、Pillow 13.0.0、pypdf 6.21.4 验证。

```bash
python3 scripts/talk_organizer.py probe --input-dir examples --output work/result.json --probe-out work/probe.json
python3 scripts/talk_organizer.py build --input-dir examples --plan examples/talk_plan.json --pptx work/talk_deck.pptx --render --result work/result.json
python3 scripts/talk_audit.py --input-dir examples --pptx work/talk_deck.pptx --result work/result.json --report work/audit.json
python3 examples/run_selftest.py
```

[输入案例](examples/case.json)、[编排方案](examples/talk_plan.json)和[示例结果节选](examples/example_result.json)使用合成材料。自测在临时目录生成 POTX、PPTX、图像和 PDF。含 python-pptx 的运行环境会执行完整构建、自带 headless LibreOffice 或 PATH 中的渲染工具和故障注入。

## 输入与方案

- `case.json` 在顶层或 `constraints` 等约束块中提供 `duration_min`、`max_slides`、`audience` 和 `report_goal`。入口同时识别旧字段 `goal`，冲突时报告失败。时长限额与页数限额适用于主讲区，包括封面。计划可省略这些值，写出时必须与案例一致。
- `main_slides` 和 `backup_slides` 采用演讲顺序。每个内容页有 `claim`、`bullets`、`speaker_notes`、`evidence_strength` 和 `source_anchors`，必要时加 `conditions`。主讲页的 `time_min` 必须是正数，备页为零。证据等级为 `strong_empirical`、`moderate_conditional`、`preliminary` 或 `unverified`。仅介绍汇报主题的无科学断言封面可用 `unverified`。
- 证据锚点使用输入目录相对路径 `source_file`、逐字 `quote` 以及 `locator`（如「结果，第二段」）。PDF 必填从 1 开始的物理 `page`。旧方案可使用 `source_ref` 指定同一文件。数字和百分比应能从该页核实过的引文中找到。PDF 优先用 pypdf 提取，文字层不足时尝试 pdftotext，扫描页需补可核验文字或记录缺项。
- `figure` 可含 `file` 和 `caption`，`table` 用 `rows` 或 `headers` 加 `rows` 生成 PowerPoint 原生表格。多项使用 `figures` 和 `tables`。图应使用实际输入提供的图像或来自原材料的导出图，并保留来源锚点。
- `template_file` 接受 `.pptx` 或 `.potx`，`starting_deck` 接受 `.pptx`。优先使用案例指定文件。通过 1 起算的 `source_slide` 保留起稿原页，可将原页移入主讲或备用区，未选页移除。原页标题需要与方案的 `claim` 一致。要替换页内容时，写一张新页并记录原页取舍。起稿与独立模板同时提供时须有相同页面尺寸，保留两者母版，新页使用独立模板。新页按母版和占位符语义选版式，允许通过 `layout` 精确指定版式名称。
- `qa_preparation` 写 `question`、`answer_points`、`supporting_slide` 和同格式的 `source_anchors`。`supporting_slide` 在计划中按「主讲页 + 内容备页」从 1 起算。生成时按实际分隔页位置换算，并在每个问答页和结果中记录物理支撑页号。用 `deferred_items`、`uncertainties` 和可选的 `disposition_reason` 记录取舍。案例要求的额外结果字段通过 `contract_fields` 提供。

## 输出与核验

`result.json` 保留案例标识、原始契约、逐页证据、Q&A、模板/字体、变更记录及运行状态。PPTX 内记录各页角色和用时，审计解析实际播放顺序，交叉核对每页计划、主备页数、用时和主讲备注。备页统计包括分隔页和问答页。审计还核对嵌套契约、来源文件内的引文、适用范围和绝对化措辞、字体字号、文本框和表格溢出，以及预览时间和图像内容。独立 `soffice` 重新导出 PPTX，再用 `pdftoppm` 逐页比较 PDF 与 PNG。所有预览和结果放在同一输出目录树下。

`probe` 可用标准库。缺 python-pptx 时 `build` 保存 `indeterminate` 结果并退出 1。缺渲染器、验证依赖或存在审计问题时，已生成的演示文件与原因以 `partial` 状态保留。审计退出码为 0（通过）、1（问题）、2（检查依赖缺失）。字号和溢出是布局估算，科学释义、继承字体和复杂排版仍需结合实际渲染逐页检查。
