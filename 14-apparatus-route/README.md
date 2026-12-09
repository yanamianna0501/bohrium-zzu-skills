# 实验装置与技术路线图

`sci-apparatus-route` 面向 [实验装置图与技术路线图](https://play.bohrium.com/challenge/challenge-9034312d)。它将原文支持的单元、接口、步骤与流线转为分层 SVG，支持修改现成 SVG，并对拓扑、来源、运行契约和真实导出做可复跑核查。入口见 [SKILL.md](SKILL.md)。

## 最小示例

以下命令使用脱敏的合成协议，输出位于工作目录。Harbor 中传入 `/input`，将最终文件写入 `/app/output`。

```bash
python3 scripts/route_builder.py probe --input-dir examples --output work/result.json --probe-out work/probe.json
python3 scripts/route_builder.py build --input-dir examples --spec examples/route_spec.json --svg work/apparatus_route.svg --render
python3 scripts/route_audit.py --input-dir examples --svg work/apparatus_route.svg --result work/result.json --report work/audit.json
python3 examples/run_selftest.py
```

合成示例节选见 [example_result.json](examples/example_result.json)。要强制自测实际生成并核对 PNG/PDF，可设置 `ROUTE_REQUIRE_REAL_EXPORTS=1`。

## 构建字段

| 对象 | 字段 |
|---|---|
| 顶层 | `title`、`subtitle`、`diagram_mode`（`apparatus`、`route`、`hybrid`）、`units`、`flows`。可填 `main_sequence`、`protocol_sections`、`uncertainties` 和 `contract_fields`。 |
| 单元 | `id`、`label`、`zone`、`step_num`、`step_role`（`main` 或 `branch`）、`ports`。可填 `quantity`、`params`、`terminal`、`termination_condition` 和明确独立的 `standalone`。`x/y/width/height` 可覆盖布局。 |
| 端口 | 单元内唯一的 `id`、`kind`、`direction`（`in` 或 `out`）、`side`（`top/right/bottom/left`）。可填 `offset`（边长的 0 到 1 间比例）和 `label`。回流和信号端口须明确方向。 |
| 流线 | `id`、`source`、`target`、`port_from`、`port_to`、`stream_type`，可填 `label`、`condition`。未指定端口时，构建器使用唯一匹配端口或生成标为 `diagrammatic` 的示意端口。 |
| 来源 | 单元、流线及独立证据对象的 `source_file` 和 `quote`。路径相对输入目录。PDF 用 `source_page` 指定物理页码。可用 `source_locator: {line_start, line_end}` 指定从 1 开始的抽取文本行号。兼容只包含相对文件路径的 `source_ref`。 |

端口图形分别为圆形入口、方形出口、菱形回流、三角形信号和五边形排放。流线用 `data-port-from` 和 `data-port-to` 指向上下游组内的端口 ID。流类为 `feed`、`step`、`branch`、`recycle`、`waste`、`energy`、`signal`、`unknown` 和 `unspecified`。缺失流类用 `unspecified` 并生成不确定项。坏端点与不兼容端口返回退出码 2。

带编号节点按原文建立主序列。用 `branch` 表示从主线分出的支路，用下游连线表示合流，或用 `terminal: true` 标明终止。回流以 `recycle` 显式连回上游。条件可用摘录中的短语，或用 `{text, source_file, source_page, quote}` 单独提供依据。参数可用字符串，或用同样格式的证据对象数组。核查限定在指定文件和定位范围内。

默认检查引用页中的步骤编号与覆盖范围。多个流程共用一份材料时，`protocol_sections` 可填写由 `source_file`、可选 `source_page` 与 `source_locator` 组成的列表，覆盖题目要求的完整原文区段。单项引文的定位只缩小引文查找范围。审计支持常见的中英文步骤标题和编号列表，并按同一文件中的原文位置核对顺序。

## 编辑现有 SVG

下面使用 [独立 SVG 夹具](examples/external_route_svg.txt) 和 [编辑操作](examples/external_edits.json)。夹具以 `.txt` 保存原始 SVG XML，命令可直接读取，自测时会复制为临时 `.svg` 文件。

```bash
python3 scripts/route_builder.py edit --input-dir examples --source-svg examples/external_route_svg.txt --edits examples/external_edits.json --svg work/edit/apparatus_route.svg --render
python3 scripts/route_audit.py --input-dir examples --source-svg examples/external_route_svg.txt --svg work/edit/apparatus_route.svg --result work/edit/result.json --report work/edit/audit.json
```

可用 `--source-result` 读取上次结果中的清单，或在编辑 JSON 中提供 `unit_manifest`、`flow_manifest`。现有图元可通过 `data-unit-id`、`data-flow-id`、`data-role` 识别，也可经清单中的 `svg_id` 和 `body_id`、`label_id`、`params_id`、`termination_id`、`line_id` 绑定。通过 `layers` 指定自定义 `units`、`flows` 与 `legend` 图层 ID。结构编辑中的端口锚点和路径使用同一 SVG 坐标系。原件中复杂变换、样式和非标准图元可保留，相关几何需对照预览。

| 操作 | 必填字段 |
|---|---|
| `update_text` | `target_id`、`new_text`。用于非清单文本或单个 `tspan`。 |
| `update_params`、`update_step` | `unit_id`，以及 `params` 或 `changes`。步骤可更改名称、编号、主线或支路身份、终止和来源。 |
| `relabel_port`、`relabel_flow` | `unit_id`、`port_id`、`label`，或 `flow_id`、`label`。端口清单的 `label_id` 可绑定已有的可见文字标注。 |
| `add_unit`、`add_step`、`remove_unit`、`remove_step` | 新增用完整 `unit`，包括坐标、尺寸和端口。移除用 `unit_id`，同一批次移除或重连关联流线。 |
| `add_flow`、`remove_flow`、`relink_flow` | 分别使用含端口的 `flow`、`flow_id`、`flow_id` 与包含新端点、端口或流类的 `changes`。 |

操作按顺序应用，整批通过校验后写出 SVG。未知操作、无效目标或最终悬空的连接使整批失败。可用 `preserve_ids` 明确指定此批操作必须保留的图层或图元。编辑记录其结构指纹和全部增删改 ID，审计传入原件时会独立复算。应使用包含所需资源的自包含 SVG。

## 环境、结果与复核

- Python 3.10+ 可执行构建、编辑、契约与大部分审计。PDF 引文优先使用 `pypdf`，可用 `pdftotext` 降级。无可抽取文本时报告边界。
- 探针查找 `environment/resources.yaml`，可用 `--resources` 指定。探针记录实际命令和可导入库，包括 CairoSVG、librsvg、Inkscape、LibreOffice、Poppler、PyMuPDF、ReportLab 和 Pillow。ReportLab 单独可用时不代表可以忠实渲染 SVG。
- `--render` 生成 PDF 和 PNG，默认 300 DPI。优先通过 SVG 渲染器生成 PDF，再用 Poppler 或 PyMuPDF 从 PDF 栅格化。核对 PNG 编码、像素尺寸与 DPI、PDF 页数和物理尺寸，以及可探测的文本与字体。审计对比当前 PDF 与 PNG，并从当前 SVG 重渲染 PDF 做图像比较。SHA-256 绑定本轮 SVG、PNG 和 PDF，旧预览发生替换时会报错。
- `result.json` 原样保留 `case_id`、`output_contract`，支持嵌套对象、数组和类型声明。输出包含清单、来源定位、`audit_summary`、`render_report`、`edit_diff` 和 `run_status`。审计有错误时退出码为 1，只有警告时返回 `partial`。缺少渲染或核验工具时保留可用产物并记录边界。原文的科学含义与复杂图面仍需人工核查。
