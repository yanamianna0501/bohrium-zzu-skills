# 生物机制图与通路图（challenge-83d4f050）

`sci-bio-pathway` 将来源锚点、实体类型、区室、关系方向与定量标签写入可编辑 SVG。结果清单从 SVG 提取。审计从指定输入文件重新定位引文，再对照实际图元、输出契约和预览文件。

## 运行与依赖

使用 Python 3.10+。标准库支持通路构建、局部编辑、几何审计和文本锚点。PDF 引文用 pypdf 或 pdftotext，预览用 rsvg-convert、Inkscape、CairoSVG 或 PyMuPDF。PDF 页尺寸及像素检查分别使用 pdfinfo 或 pypdf、pdftoppm 或 PyMuPDF。Pillow 支持完整 PNG 像素解码和 PNG/PDF 跨格式像素对比，标准库另支持常见 8 位非交错 PNG 的同格式比对。ReportLab 在探针中独立列出供识别环境。缺少 SVG 渲染器时交付 SVG，并记录预览缺失。

```bash
python3 scripts/pathway_builder.py probe --input-dir examples --output work/result.json --probe-out work/probe.json
python3 scripts/pathway_builder.py build --input-dir examples --spec examples/pathway_spec.json --svg work/pathway.svg --render --out-dir work --result work/result.json
python3 scripts/pathway_audit.py --input-dir examples --svg work/pathway.svg --result work/result.json --report work/audit.json --update-result
python3 examples/run_selftest.py
```

`probe` 读取 `environment/resources.yaml` 的工具声明和文件指纹，记录当前进程实际探测到的工具。可传 `--resources` 指定位置。导出检查依据当前 SVG 指纹、输出指纹、预期像素或页尺寸、从当前 SVG 重新渲染的 PNG 像素和 PDF 页面栅格。PNG 分辨率指按 SVG 的 96 CSS px/in 计算的有效分辨率。跨格式比较使用白底合成后相同尺寸的像素差，需 Pillow。缺工具时报告 `unverified`。具有科学含义的标注仍需核对原材料和渲染预览。

## 来源与契约

- 输入实例见 [pathway_spec.json](examples/pathway_spec.json)。`source_file` 是相对于输入目录的文件名，`source_ref` 兼容旧版。PDF 用从 1 起算的 `page`。引文只在该文件及指定页匹配。
- 实体 `kind` 可用 `ligand`、`receptor`、`protein`、`complex`、`gene`、`metabolite`、`process`。区室可用 `extracellular`、`plasma_membrane`、`cytoplasm`、`mitochondria`、`nucleus`。两个字段均支持显式 `unspecified`。
- 关系可用 `activation`、`inhibition`、`binding`、`modification`、`translocation`、`transcription`、`unknown`。提供支持给定方向和两端实体的精确引文。英文和中文采用常见实体、区室与关系词核查，复杂语法、别名和间接作用需人工确认。建议引用含主语、关系和宾语的一个完整分句。
- `output_contract` 支持字段列表、字段映射或 `schema` 对象。递归核对 `properties`、`required`、`items`、类型、枚举和其他受支持的约束。使用 `required_files` 声明相对输出目录的交付件。额外结果字段可写进 `contract_fields`。
- `audit.status` 表示确定性检查是否发现错误，`audit.verification` 记录通过、部分验证或失败的覆盖情况。渲染器、扫描页或科学含义待确认时，在 `run_status.reasons` 和审计报告中保留原因。

## 编辑已有 SVG

```bash
python3 scripts/pathway_builder.py edit --input-dir input --source-svg input/original.svg --edits edits.json --svg work/pathway.svg --render --result work/result.json
```

`edits.json` 含 `operations` 数组，按顺序执行。科学内容变更时可附 `evidence`，包括 `source_file`、`quote` 及 PDF `page`。以下省略了具体来源内容。

| 操作 | 字段 |
|---|---|
| `add_node` | `node` 对象，使用建图实体字段。可指定图层局部坐标 `x`、`y` |
| `remove_node` | 节点 `id`，同时移除其关联边 |
| `update_node` | 节点 `id`、`fields`。可更新 `label`、`kind`、`compartment` 和来源 |
| `move_compartment` | 节点 `id`、`compartment`。重连关联边，可指定画布坐标 `x`、`y` |
| `flip_edge_polarity` | 边 `id`。在激活与抑制间切换，已有边标签可通过 `new_text` 更新 |
| `edit_quantitative_label` | 图元 `id`、`value`、可选 `field`（`quantitative_label` 或 `fold_change`）。编辑边时设 `target: "edge"` |
| `update_text` / `update_attr` | SVG `target_id`，指定 `new_text` 或 `attrs` |

外部 SVG 可参考 [external_pathway_svg.txt](examples/external_pathway_svg.txt)，使用时将该文件复制为临时 `.svg`。区室组用 `data-compartment`，节点组用 `data-entity-id`、`data-kind`、`data-compartment`，边组用 `data-edge-id`、`data-source`、`data-target`、`data-relation`。用 `data-source-file`、`data-quote` 和可选 `data-source-page` 声明出处。图层可用 `data-pathway-layer` 标记为 `entities`、`edges`、`compartments` 或 `legend`。若组内有多个图形，通过 `data-geometry-id` 指向主图元。已有自定义标签 ID 用 `data-label-id`、`data-fold-change-id` 或 `data-quant-id` 指定。使用直接属性或内联样式，支持矩形、圆、椭圆及直线、折线和常见 SVG 路径。加载器保留已有组、命名空间、ID 与注释，变更记录包含原件与输出的 SHA-256。选择额外的已知区室时，先用 SVG 编辑器在现有 source 画布上补齐相应的已标注区室框。

合成输出节选见 [example_result.json](examples/example_result.json)。
