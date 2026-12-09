---
name: sci-schematic-diagram
description: >-
  从科研材料生成分层 SVG，或局部编辑已有 SVG 与 draw.io 示意图。适用于实验流程、
  结构层级、概念框架和来源明确的关系图。保留可编辑文字、元素证据和修改记录，
  并核查实际 PNG/PDF 预览和期刊物理尺寸。
---

# 科研示意图生成与编辑

## 读取输入并保存检查点

1. 在 `/app/work` 读取 `/input/case.json`、`/input/task.md` 和题目提供的实际附件。先确认原始图稿、源材料、交付文件名和导出要求。
2. 按输入保留 `case_id` 和 `output_contract`。将动态契约所需的结果字段写入工作 JSON 的 `contract_fields`，按契约填写内部对象和数组。
3. 探测 `environment/resources.yaml`、本机命令、Python 库与字体，并保存检查点。清单位于其他位置时传 `--resources`。

```bash
python /skills/weekly-skill/scripts/schematic_builder.py probe --input-dir /input --output /app/output/result.json --probe-out probe.json
```

## 从材料建立或局部编辑图稿

- 建图时按 [README.md](README.md) 填写节点、关系、容器和标注。每个关键元素一条记录，提供相对 `/input` 的 `source_file`、连续 `quote` 和可复核的 `locator`。PDF 优先注明从 1 开始的 `page`。原文未给足的信息记录于 `uncertainties`。
- 边以 `source`、`target`、`relation` 明确端点、方向和关系。激活用箭头，抑制用平头，时序保留箭头方向，双向关系显示两端，层级可用外框表示。数字和单位放在同一标签中，并在来源记录填写 `value` 和 `unit`。
- 局部编辑时先读取原 SVG 元素 ID 或 draw.io 页与 mxCell ID，再把修改逐项写入 `operations`。用 `provenance_records` 记录修改前后的实际解释和原文依据。导入 SVG 允许用 `svg_id` 或 `label_id` 绑定原有元素。保留原稿的图层、非目标元素和编辑器元数据。
- 按实际期刊要求填写 `journal`。用环境探测结果选择可用字体，保留 SVG 原生 `<text>` 或 draw.io 原生标签。

新建 SVG、编辑现有 SVG 或编辑现有 draw.io 时，选用对应命令：

```bash
python /skills/weekly-skill/scripts/schematic_builder.py build --input-dir /input --spec schematic_spec.json --svg /app/output/diagram.svg --render
python /skills/weekly-skill/scripts/schematic_builder.py edit --input-dir /input --source /input/existing.svg --edits edit_ops.json --svg /app/output/diagram.svg --render
python /skills/weekly-skill/scripts/schematic_builder.py edit --input-dir /input --source /input/existing.drawio --edits edit_ops.json --drawio /app/output/diagram.drawio --svg /app/output/diagram.svg --render
```

## 核验实际结果与预览

```bash
python /skills/weekly-skill/scripts/schematic_audit.py --input-dir /input --result /app/output/result.json --report /app/output/audit.json
```

检查每个失败项所指向的元素、来源文件、契约字段或导出件，再修正工作 JSON 并重跑。审计退出码为 `0`（通过）、`1`（发现错误）或 `2`（部分验证）。PDF 引文通过 `pypdf` 或 `pdftotext` 复核。扫描页缺少文字时，保留页码和待核项。字体或渲染器缺失时保留原生图稿，并在 `run_status` 记录实际可用产物。输入无法读取时标记 `indeterminate`。

打开实际 PNG 和 PDF，人工对照科学语义、字形、图例、遮挡、连线和目标期刊要求。最终在 `/app/output` 交付原生可编辑图、实际预览、元素证据、版本及修改记录，以及保留原契约的 `result.json`。
