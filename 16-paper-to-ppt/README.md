# 论文转学术 PPT（`ppt-c7b80f0d`）

[SKILL.md](SKILL.md) 是 Harbor 入口。流程读取 PDF 或 Markdown、文本等材料，按案例约束生成继承实际母版与版式的可编辑 PPTX，并提供逐页证据、讲解备注和可复核的 PDF/PNG。

## 运行

输入目录放置 `case.json`、`task.md`、原论文、附件及可选模板。运行目录用于页计划和探针盘点，产物目录用于最终 JSON 和演示文件。

```bash
python3 scripts/paper_to_ppt.py probe --input-dir examples --output work/checkpoint.json --inventory-out work/inventory.json
python3 scripts/paper_to_ppt.py build --input-dir examples --plan examples/slide_plan.json --pptx work/presentation.pptx --render --out-dir work --result work/result.json
python3 scripts/ppt_evidence_audit.py --input-dir examples --pptx work/presentation.pptx --result work/result.json --report work/audit.json --update-result
python3 examples/run_selftest.py
```

仓库内的 [页计划示例](examples/slide_plan.json) 引用了由自测在临时目录生成的模板和图像。直接运行上面的示例构建会得到带 `template_fallback` 和 `missing_media` 的部分产物。[结果节选](examples/example_result.json) 展示诊断格式。完整正向流程由自测运行。

## 页计划字段

| 字段 | 约定 |
| --- | --- |
| `template_file` | 输入目录内的 PPTX 或 POTX。案例指定的模板优先。未指定时可使用唯一候选。默认清除样例页，保留母版、主题及版式。若设置 `clear_template_slides: false`，用 `retained_slides` 按顺序映射每个保留页。 |
| `audience`、`duration_min`、`slides` | 使用 `case.json` 的目标听众、时长和页数。支持根级及 `constraints`、`requirements`、`presentation` 等节的约束。每页 `duration_seconds` 大于零，总和不超过案例预算。 |
| 页级文字 | `narrative_role`、`claim`、`bullets`、`speaker_notes`。主线涵盖标题、研究问题、方法、结果及局限结论。可按探针指定 0 起始的 `master_index` 和 `layout_index`。 |
| `source_anchors` | 每项含输入相对 `source_file` 与连续原文 `quote`。PDF 增加 1 起始物理 `page`。兼容旧计划的 `source_ref` 路径字段。 |
| 图表与公式 | `figure_ref` 接受 `Fig. 1`、`Table 2`、`Eq. 3` 等原文标号。`figure_source_file` 和 `figure_page` 用于消除歧义。 |
| 图片与表格 | 使用 `image_file` 引用附件，或用 `pdf_figure` 指定 `source_file`、`page` 和 `image_index`（1 起始）或 `crop: [left, top, width, height]`（旋转后页面左上原点，单位为 PDF 点）。同时提供时，指定内嵌图不可提取才尝试裁图。`table` 含可选 `headers` 和矩形 `rows`，生成原生可编辑表格。 |
| `contract_fields` | 补充案例专有结果字段。递归校验支持必填字段、字段类型、数组元素和局部 JSON Schema 引用，以及必需文件路径。保持 `case_id` 与 `output_contract` 原样。 |

探针可加 `--media-dir work/media` 盘点内嵌图片，并记录每页的提取工具和索引。使用原文图注或裁图区确认对象属于正确的图号。表、公式及编号识别采用文本启发式，图像 PDF 无文本层时保留页号与缺文诊断。

## 依赖与运行状态

- Python 3.9+ 标准库可运行 Markdown/文本盘点、递归契约检查和 OOXML 审计。构建需要 `python-pptx` 1.x 与 Pillow。PDF 文本依赖 Poppler 或 `pypdf` 4+。内嵌图提取可用 `pypdf` 加 Pillow 或 Poppler `pdfimages`。
- 完整渲染与复验需要 LibreOffice `soffice`、Poppler `pdftoppm`、`pdffonts` 和 Fontconfig `fc-list`。裁图界限由 `pdfinfo` 或 `pypdf` 核验。可在页计划指定 `latin_font` 及 `cjk_font`。导出字体比对使用 PDF 字体名与 PPTX 声明字体，结合本机字体清单记录可能的替换。
- 缺少构建依赖或违反强制案例约束时，构建退出 1 并写入 `indeterminate` 结果。缺图、模板降级或渲染失败时，保留可用演示及诊断并标为 `partial`。审计失败退出 1，传入 `--update-result` 可回写至 `run_status`。
- 自测需要 Python 3.11+。标准库路径覆盖物理 OOXML、来源隔离、递归契约和降级诊断。完整路径还需要 ReportLab 来生成临时论文 PDF，并真实渲染后检验母版、图表、备注、越界、字体与预览时序。尺寸和备注重复检查是启发式，科学论证和听众适配仍需逐页复核。
