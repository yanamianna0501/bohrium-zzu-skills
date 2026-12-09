# 科研示意图生成与编辑（`challenge-98e5a474`）

`sci-schematic-diagram` 从材料生成分层 SVG，也可以原位编辑现有 SVG 或 diagrams.net 图稿。在 Harbor 中按 [SKILL.md](SKILL.md) 运行。

## 调用方式

Python 3.9+ 标准库支持 XML 编辑、契约校验、文本来源和 PNG 结构核验。下面的命令在技能目录执行。示例输入是合成材料，执行时产物写入临时目录。

```bash
work=$(mktemp -d)
python3 scripts/schematic_builder.py probe --input-dir examples --output "$work/result.json" --probe-out "$work/probe.json"
python3 scripts/schematic_builder.py build --input-dir examples --spec examples/schematic_spec.json --svg "$work/diagram.svg" --render
python3 scripts/schematic_audit.py --input-dir examples --result "$work/result.json"
python3 examples/run_selftest.py
```

| 输入 | 字段 |
|---|---|
| 建图 JSON | `nodes`（`id`、`label`、`category`、可选坐标与尺寸）、`edges`（`id`、`source`、`target`、`relation`、可选 `label`）、`containers`（`id`、`label`、`children`）、`annotations`（`id`、`text` 或 `value` 与 `unit`、可选坐标） |
| 证据 | 工程根之外的运行输入以相对 `--input-dir` 的 `source_file` 指定。附原文连续 `quote` 与 `locator`，PDF 可给从 1 开始的 `page`。兼容路径形式的 `source_ref`。 |
| 契约 | `contract_fields` 或 `--contract-fields FILE` 提供案例要求的自定义值。脚本产生的已知字段与原输入身份优先，同一对象内其余键保留。校验支持字段清单、字段映射、内嵌 schema、嵌套对象、数组项和必需文件。 |
| 期刊 | `journal.width_mm`、`height_mm`、`dpi`、`min_dpi`、`font_family`、`embed_fonts` 均可选。只设一边时按原比例计算。案例中的同名约束优先。默认 PNG 目标为 300 DPI 或 `--dpi` 参数。 |
| 审计 | 退出码 `0` 已通过、`1` 有错误、`2` 存在未验证项。报告分列 `issues`、`warnings`、`degradations`。 |

建图输入见 [schematic_spec.json](examples/schematic_spec.json)。[example_result.json](examples/example_result.json) 是合成结果节选。将结果和实际图稿写到同一输出目录或其子目录，`exports` 记录相对于 `result.json` 的路径。

## 编辑已有图稿

```bash
python3 scripts/schematic_builder.py edit --input-dir inputs --source inputs/existing.svg --edits edits.json --svg output/diagram.svg --render
python3 scripts/schematic_builder.py edit --input-dir inputs --source inputs/existing.drawio --edits edits.json --drawio output/diagram.drawio --svg output/diagram.svg --render
```

- 用 `operations` 按顺序执行 `add_node`、`remove_node`、`relink_node`、`add_edge`、`remove_edge`、`relink_edge`、`update_label` 或 `update_style`。新元素用 `id`，现有元素用 `target_id`。连线用 `source` 和 `target` 指定端点。移入另一层或组时传 `parent_id`。带连接的节点可以先移除或改接边，也可以在删除时设置 `cascade: true`。
- SVG 用元素 ID 定位，`update_style` 的 `style` 是属性对象，通常指向具体形状。原有 `update_text`、`update_attr`、`remove_element` 仍可调用。改接支持矩形、圆或椭圆端点，更新 `line`、`path` 或 `polyline` 的直线路由。旧连线没有端点元数据时须明确给出两个端点。自定义曲线或复杂变换需人工确认。样例见 [edit_ops.json](examples/edit_ops.json)。
- draw.io 支持独立 `mxGraphModel`、普通和压缩 `mxfile` 页。多页文件以 `page` 指定页 ID 或名称。样式可用字符串或键值映射，改接默认清除旧路径点，`keep_route` 可保留。`--drawio` 输出原生图稿，`--svg` 由 draw.io CLI 导出所选页作为预览源。
- 在 `provenance_records` 为改动填写 `kind`、`id`、`label` 和原文证据。外部 SVG 可用 `svg_id` 或 `label_id` 直接匹配作者提供的 ID。审计对照元素目标、标签、连线端点和标记，结合实际预览复核科学解释。

## 导出与验证

| 工具 | 用途 |
|---|---|
| `rsvg-convert`、`inkscape`、`cairosvg` | 从 SVG 生成真实 PNG 和 PDF。 |
| `svglib` 与 `reportlab` | 给受支持的简单 SVG 导出 PDF。 |
| `pdftoppm`、`pypdf`、`pdfinfo`、`PIL` | 从 PDF 生成 PNG 或做实际栅格化检查，核对 PDF 页数和尺寸，核对 PNG 结构、像素尺寸及 DPI。 |
| `fc-list`、`pdffonts` | 核对已安装字体和显式要求的 PDF 字体嵌入。用实际预览检查特殊字形和字重。 |
| `pypdf`、`pdftotext` | 按指定文件和 PDF 页读取引文。扫描页需另行人工或 OCR 复核。 |

`probe` 会记录 `environment/resources.yaml` 中识别出的资源项、路径和状态，并探测实际可用工具。每次渲染使用新临时文件，成功后写入产物和 SHA-256 凭据。凭据把 PNG/PDF 与当次 SVG 及原生源文件绑定。手工提供的导出件可以核对尺寸和格式，缺少可复核凭据时会标为部分验证。缺少渲染或核验工具时，保留实际完成的产物和具体原因。
