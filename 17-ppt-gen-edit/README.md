# 学术 PPT 生成与编辑（`ppt-6ad93034`）

[academic-ppt-gen-edit](SKILL.md) 从科研资料创建可编辑 PPTX，或在既有演示稿中定点改字、更新讲稿及插入原生表图。输出包括页级来源映射、局部编辑记录、可选原稿快照和 PDF/PNG 预览。

## 依赖

- Python 3.9+ 标准库可读取 PPTX 包、核对来源和验证结果契约。构建、编辑需 `python-pptx` 1.0+ 及其依赖（含 Pillow 和 XlsxWriter）。
- PDF 资料优先用 `pypdf` 4+ 读取，失败时用 Poppler 的 `pdftotext`。扫描件需要先获得可核对的 OCR 文本及原页定位。
- 预览使用 LibreOffice 7.4+ 的 `soffice` 和 Poppler 的 `pdftoppm`。审计用 `pdfinfo`、`pdffonts` 或 `pypdf` 检查页数和字体。可用 `fc-list` 枚举字体。缺少依赖时探针和标准库检查仍可运行，未完成的交付记录为 `partial` 或 `indeterminate`。

## 最小调用

从本目录执行以下命令。示例仅使用合成科研材料，二进制产物写入临时目录。

```bash
work=$(mktemp -d)
python3 scripts/ppt_gen_editor.py probe --input-dir examples --output "$work/probe.json" --inventory-out "$work/inventory.json"
python3 scripts/ppt_gen_editor.py build --input-dir examples --spec examples/deck_spec.json --pptx "$work/deck.pptx" --render --result "$work/result.json"
mkdir "$work/edit"
python3 scripts/ppt_gen_editor.py edit --input-dir examples --source-pptx "$work/deck.pptx" --edits examples/edit_plan.json --pptx "$work/edit/deck.pptx" --backup-pptx "$work/rollback.pptx" --render --result "$work/edit/result.json"
python3 scripts/ppt_edit_audit.py --input-dir examples --pptx "$work/edit/deck.pptx" --result "$work/edit/result.json" --source-pptx "$work/deck.pptx" --edit-plan examples/edit_plan.json --report "$work/edit/audit.json"
python3 examples/run_selftest.py
```

[建稿规范示例](examples/deck_spec.json) · [编辑计划示例](examples/edit_plan.json) · [结果节选](examples/example_result.json)

### 计划字段

| 入口 | 字段与行为 |
|---|---|
| 建稿 | `template_file` 接受输入目录中的 PPTX/POTX。可以用 `master_index` 和 `layout_index` 或 `layout_name` 选槽位。数值索引从 0 开始。每页提供 `claim`、`bullets`、`speaker_notes`、`source_anchors`。可选 `image_file`。 |
| 编辑 | `operations` 逐项执行，`slide_index` 从 1 开始。支持 `replace_text`、`update_title`、`update_bullets`、`update_notes`、`add_image`、`add_table`、`add_chart`、`add_slide`。新增页追加到末尾。|
| 定点替换 | 提供 `old_text`、`new_text`，可用 `shape_name`、`shape_id` 或两者共同定位。指定定位器时必须唯一命中。正整数 `occurrence` 从 1 开始，按形状与段落顺序计数，默认 `"all"`。段落内相邻 run 可参与同一次匹配，保留各 run 的属性。 |
| 原生表格 | 建稿使用 `table` 或 `tables`，编辑使用 `add_table` 与 `table`。提供非空矩形 `rows`，首行为表头。可指定 `font_pt`。 |
| 原生图表 | 建稿使用 `chart` 或 `charts`，编辑使用 `add_chart` 与 `chart`。提供 `chart_type`（`bar`、`line`、`scatter`）、`categories`、`series`（每项含 `name`、`values`）。散点图用数值型 `categories` 表示 X，其余类型使用类别轴。图表的数据工作簿内嵌在 PPTX。 |
| 表图定位 | 可提供 `left_in`、`top_in`、`width_in`、`height_in`、`shape_name` 和 `source_file`。当页只有一个已核实来源时，数值可继承该来源。 |
| 证据 | 每页至少一个锚点，注明 `source_file`、`quote` 和/或 `data`，以及页码、章节、表号等 `locator`。PDF 页码从 1 开始。旧字段 `source_ref` 可作为 `source_file` 的别名。 |
| 多轮版本 | 新建页和编辑页把证据写入 PPTX 页扩展，再汇总到 `slides_manifest`。可通过编辑计划的 `base_slides_manifest` 带入前轮映射，也可用 `slides_manifest` 或操作内的 `source_anchors` 补充当前证据。外部原稿的未编辑页可在结果清单补录锚点，原页 XML 保持原样。|
| 评测契约 | 在 `contract_fields` 填入案例要求的额外结果字段。审计读取原始 `case.json`，验证原样保留的 `case_id`、`output_contract`，递归核对必填键、数组项、声明类型和文件。 |

### 审计与异常

- 编辑审计请同时提供原稿和原编辑计划。审计以幻灯片 ID 对齐源稿和输出，核对数量、顺序与授权目标。未编辑页比较幻灯片、布局、母版、备注及关联媒体的指纹，覆盖形状位置、属性和嵌入文件内容。
- 引文、数据和新增原生表图的数值均在指定文件中核对。对原生对象的数值核验属于来源存在性检查，行列配对、单位、统计口径与科研结论仍需核读对应表图和上下文。
- 预览审计检查页数、PNG 与 PDF 逐页像素对应、空白页、字体嵌入和显式字体的替换，并核对文件时间和生成时记录的 SHA-256。有标题文本时也核对 PDF 页标题。文本框溢出来自 OOXML 尺寸与排版近似，复杂模板仍需逐页目检。
- 逐页字体报告的 `font_substitutions` 记录以下度量兼容替换：Arial → Liberation Sans、Calibri → Carlito、Times New Roman → Liberation Serif、Cambria → Caladea、Courier New → Liberation Mono。这些替换计入审计警告。缺少请求字体且未发现对应的兼容字体，或 PDF 字体未嵌入，均导致审计失败。
- 审计失败退出 1 并列出问题。编辑失败退出 2，若已指定快照则可用原稿回退。缺少渲染能力时保留可编辑稿和证据，结果状态为 `partial`。输入材料与渲染输出按运行时配置存放。
