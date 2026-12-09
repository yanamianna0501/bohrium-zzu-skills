# 可编辑科研图形摘要

`sci-graphical-abstract` 对应 Harbor 赛题 `graphical-abstract-7030fff2`。它把问题、方法、结果和结论放入单页分层 SVG，用原生文本、图元和带标记的关系线保存编辑能力。每个科学元素携带来源记录。交付清单能追溯到原始附件、SVG 修订及实际 PNG/PDF。 [SKILL.md](SKILL.md)

## 依赖与调用

Python 3.9+ 标准库运行建图、编辑、契约与文字来源审计。首选 `rsvg-convert` 或 CairoSVG 生成 PDF，可尝试 Inkscape、无界面 LibreOffice 或 PyMuPDF。用 Poppler 的 `pdftoppm`，或用 PyMuPDF 与 Pillow 将同一份 PDF 渲染成指定分辨率的 PNG。PDF 文字证据支持 `pypdf` 和 `pdftotext`，扫描页无可用文本层时记录待复核。具备 `pdfinfo` 或 PDF Python 库时复核页数和物理尺寸。具备 `pdffonts` 时记录字体嵌入和替换情况。

LibreOffice 按 `GA_SOFFICE`、`PATH` 上的 `soffice`、Codex 随附的无界面版本及 macOS 应用目录的顺序查找。每次尝试使用独立的临时用户配置。转换失败或 PDF 未通过校验时继续尝试其他候选和后端。所有 PDF 后端均不可用时保留 SVG，记录导出失败并返回 `partial`。

```bash
python3 scripts/ga_builder.py probe --input-dir examples --output /tmp/ga/result.json --probe-out /tmp/ga/probe.json
python3 scripts/ga_builder.py build --input-dir examples --spec examples/ga_spec.json \
  --svg /tmp/ga/graphical_abstract.svg --render --dpi 300 --result /tmp/ga/result.json
python3 scripts/ga_audit.py --input-dir examples --svg /tmp/ga/graphical_abstract.svg \
  --result /tmp/ga/result.json --report /tmp/ga/audit.json
python3 examples/run_selftest.py
```

`probe` 和建图命令查找 `environment/resources.yaml`，也支持 `--resources FILE`。清单记录工具声明，实际命令和模块探测决定可用能力。自测包含真实导出和 PDF 文字抽取，需要可工作的渲染工具链。

## 图面规格

| 字段 | 用法 |
|---|---|
| `title` / `subtitle` / `width` / `height` / `font_family` | 宽度为 760–2400 CSS px，默认 1200。省略高度时自动增至 1600 px 上限。显式高度允许 240–1600 px。超出容量时返回 `canvas_overflow` 和所需高度。可按工单指定 `font_family`。 |
| `panels` | 包含四个 `stage`。每个阶段可提供 `heading`、`points`、`entities`、`metrics` 及 `style`。`points` 至少提供 `text`，`entities` 同时提供稳定的 `id` 与 `text`。阶段需有要点、实体或指标。 |
| `metrics` | 每项包含 `label`、数字 `value`、显式 `unit`、实验 `condition` 和来源。顶层指标追加到结果面板。条形从零向正负方向延伸，按面板、单位和可选的 `scale` 分组。零值保留数值与零线。使用 `dimensionless` 表示量纲为一。 |
| `relations` | 每项含 `id`、端点实体 ID `from`、`to` 和 `kind`。支持 `causal`、`sequence`、`adjacent`、`contains`、`above`。关系条同时显示端点名称和可选 `label`。 |
| `conditions_summary` | 全图条件可继承到指标。用 `conditions_evidence` 提供全图条件的出处。指标可另带 `condition_quote` 或带文件与定位的 `condition_evidence`。未知条件会明示。 |
| `conditions_and_limits` / `uncertainties` / `contract_fields` | 保存适用边界、待核实项和原工单要求的定制结果字段。可在 `contract_fields.caption_notes` 保存图注与主动移出的细节。 |

每条证据使用 `source_file` 指明输入目录内的相对路径。可用 `page` 指定从 1 开始的 PDF 页，或用 `lines: [起始行, 结束行]` 限定单文件或单页中的范围。`source_ref` 可补充表号等人工定位。老格式仅在 `source_ref` 本身是现有文件的相对路径时兼容。指标的 `quote` 应连续包含对应数值和单位。CSV/TSV 可引用完整数据行，并设置 `table_column` 为包含单位的列名，例如 `Yield (mg)`；若单位写在另一列，再设置 `unit_column`。提供条件证据时，`condition_quote` 在同一来源范围内查找，`condition_evidence` 可指向另一处明确来源。引文、数值和单位通过后，仍需人工判断图面表述与研究语境是否一致。

## 局部编辑

`edit --source-svg INPUT.svg --edits edits.json --svg OUTPUT.svg --render --result result.json` 接受有序操作。全部操作验证后才写 SVG。记录源文件与修订文件的 SHA-256，以及每一步的变更。

| 操作 | 参数与效果 |
|---|---|
| `update_metric` | 生成图用 `target_id: "metric-results-0"` 和 `changes`，可同时更新数值、单位、标签、条件和来源并重排条形。外部图通过 `label_id` 或 `target_id`、可选 `value_id` 指向文字，通过 `condition_id` 指向条件；通过 `bar_id`、`zero_x` 和正的 `pixels_per_unit` 指定横条更新。 |
| `update_condition` | 指向指标、生成图 `ga-conditions` 或外部原生文本，提供 `condition` 及相应来源。在外部图可直接指向 `tspan`。 |
| `update_stage_points` / `reorder_points` | 更新生成图某个 `stage` 的完整 `points`，或给出该阶段的 `order`。建议用稳定的要点 ID。外部图用 `text_ids` 与 `points` 一一对应，增删图元用 `replace_block`。 |
| `restyle_stage` / `restyle_block` | 生成图的阶段样式可修改 `attrs` 中的 `header_fill`、`fill`、`stroke`，阶段色块与图例同步。外部或附加图层用 SVG 样式属性修改指定元素。 |
| `reorder_blocks` / `move_block` | 指定父元素的 `target_id` 和直接子元素 ID 的 `order` 重排叠放层次，省略父 ID 表示根层。也可用 `attrs` 更新目标的坐标或变换。 |
| `replace_block` / `update_text` | 用同 ID 的单个 `svg` 片段替换目标，或用 `new_text` 更新原生文字。复杂文字可编辑具体 `tspan`。 |

外部图可在编辑工单中提供修改后的 `figure_spec`，再用 `bindings` 将标准 ID 映射到原图 ID。例如 `{"panel-method":"original-process","pt-assembly":"assembly-label"}`。在生成图的 SVG 查看默认 ID。审计支持矩形面板、坐标可解析的文本、直线与箭头标记及原生条形。复杂 CSS、文本路径、外链以及任意自定义曲线须按导出报告实际复核。保留原始图层、定义和样式树，渲染输入应为自包含 SVG。

## 审计与运行状态

审计核对面板的实际文字和图元、箭头方向、空间关系、图例、单位、条件、来源文件及版本。契约支持必填字段、必需的相对文件路径、递归字段映射及 JSON Schema 风格的 `properties`、`required`、`items`、类型与限定值。遇到未支持的契约规则会记录问题。导出记录包括 SVG/PDF/PNG 哈希、单页尺寸、PNG 分辨率与后端。审计比对 PDF 文字，抽样检查生成图的色块及条形，并从当前 PDF 重渲染核对 PNG。外部设计保留视觉复核项。

`success` 表示建图与自动检查完成。缺少证据、预览或契约字段时保留可用成果并标 `partial`。缺少可用图面素材时标 `indeterminate`，且不生成占位画布。示例为合成调用节选。 [ga_spec.json](examples/ga_spec.json) · [example_result.json](examples/example_result.json)
