---
name: sci-graphical-abstract
description: >-
  从论文、数据或研究记录制作单页可编辑图形摘要，或按工单局部编辑现有 SVG。
  表达研究问题、方法、结果、结论及有据可查的实体、关系和定量编码，
  交付分层 SVG、真实 PNG/PDF 预览、逐元素来源和 Harbor 契约审计。
---

# 科研图形摘要

## 读取输入与保留检查点

在 `/app/work` 读取 `/input/case.json`、实际提供的 `task.md` 和原始附件。对照工单确定是新建还是局部编辑，以及目标格式、画布、DPI、字体、单位、适用条件和必须保留的原图元素。使用原始 PDF 页、数据表行或原图层作为证据，保留原样的 `case_id` 和 `output_contract`。把原契约要求的其他字段按原结构填入 `contract_fields`。

```bash
skill=/skills/weekly-skill
python3 "$skill/scripts/ga_builder.py" probe --input-dir /input --output /app/output/result.json --probe-out probe.json
```

探针读取 `environment/resources.yaml` 并检查实际可调用的渲染器、PDF 提取工具和字体。可用 `--resources` 指定清单位置。

## 建图与局部编辑

准备工作用 `ga_spec.json`。四个阶段分别填写有实质内容的 `problem`、`method`、`results` 和 `conclusion`。把文中有证据的实体放进 `entities`，用 `relations` 表示实际的空间关系、先后顺序或因果方向。阅读箭头代表面板顺序。用 `metrics` 记录原始数值、单位和条件，保留比较条件不同的指标分组。每个关键图元填写 `source_file`、连续 `quote` 和适用的页码、行号或表列。把适用边界和未报告信息写入 `conditions_and_limits` 和 `uncertainties`。

```bash
python3 "$skill/scripts/ga_builder.py" build --input-dir /input --spec ga_spec.json \
  --svg /app/output/graphical_abstract.svg --render --out-dir /app/output --result /app/output/result.json
```

修改现有 SVG 时，先识别要改的元素 ID 和原始图层。把局部操作写入 `edits.json`。已有分层图按实际图层修改。对于外部 SVG，提供编辑后的 `figure_spec` 和对应的 `bindings`，以便复核实际图元。字段和操作示例见 [README.md](README.md)。

```bash
python3 "$skill/scripts/ga_builder.py" edit --input-dir /input --source-svg /input/source.svg \
  --edits edits.json --svg /app/output/graphical_abstract.svg --render \
  --out-dir /app/output --result /app/output/result.json
```

新增内容超出单页时，依据工单增加合法画布空间，或在 `caption_notes` 和修改记录中明确保留转入图注的内容及其来源。缺少必要阶段内容时保留状态检查点。缺少渲染器、来源文字层或其他关键输入时，交付已完成的有效产物，并在 `run_status` 说明缺项与原因。

## 复核交付

```bash
python3 "$skill/scripts/ga_audit.py" --input-dir /input --svg /app/output/graphical_abstract.svg \
  --result /app/output/result.json --report /app/output/audit.json
```

检查四阶段可见内容、科学关系方向与图例、量值与条件、真实导出和版本一致性。复核图稿中的科学解释、比例尺、字体替换、遮挡、可读性及外部 SVG 的样式。逐项记录已确认内容与待复核项。只在修订后重新导出同一版本的预览。最终交付文件与 `result.json` 存于 `/app/output`，包含主结果、来源定位、边界与不确定性、运行状态及修改版本。保留原始附件。
