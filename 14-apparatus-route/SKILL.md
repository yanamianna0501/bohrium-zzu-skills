---
name: sci-apparatus-route
description: >-
  从原始实验材料制作或编辑装置装配图、编号工艺流程图和研究技术路线图。
  核对单元接口、物料与信号流向、分支回流及终止条件，交付可编辑 SVG、实际 PNG/PDF 预览、来源和修改记录。
---

# 实验装置与技术路线图

## 阅读原始输入并保存检查点

在 `/app/work` 阅读 `/input/case.json`、`/input/task.md` 和实际附件。定位任务要求的图稿、既有可编辑源、目标尺寸、输出格式和动态 `output_contract`。以实际材料判定部件、接口、步骤、条件和版本。记录缺失或冲突的依据。

```bash
python /skills/weekly-skill/scripts/route_builder.py probe --input-dir /input --output /app/output/result.json --probe-out probe.json
```

检查探针报告中的 `environment/resources.yaml` 与实际工具。清单位于其他位置时用 `--resources` 指定。

## 从原文建立拓扑或编辑现有 SVG

按 [README](README.md) 组织工作文件。为单元、管线、数值和条件提供 `source_file` 与逐字 `quote`，PDF 另填从 1 开始的物理 `source_page`。用 `source_locator` 指定抽取文本的行范围。全文含多个列表时，用 `protocol_sections` 指定任务要求的完整步骤范围。将动态契约所需的额外实际结果放入 `contract_fields`，按契约填写嵌套字段和类型。

- 根据原文区分主序列、并行分支、回流、废料出口、能量和信号。保留原文步骤编号和相对顺序，显式标记终止及已报告的条件。
- 已知端口按原文绑定。仅知单元级连接时，允许脚本布置示意端口，并在图面交接时说明接口位置的推定性质。流类未报告时保留 `unspecified`，歧义使用 `unknown` 并记录依据。
- 编辑任务从提供的 SVG 出发。绑定现有单元、流线和图层，提交明确的 `operations`，核查 `edit_diff` 中新增、删除、修改和保留的 ID。输出到独立路径以便对照原件。

```bash
python /skills/weekly-skill/scripts/route_builder.py build --input-dir /input --spec route_spec.json --svg /app/output/apparatus_route.svg --render
python /skills/weekly-skill/scripts/route_builder.py edit --input-dir /input --source-svg /input/original.svg --edits edits.json --svg /app/output/apparatus_route.svg --render
```

分别选择适合当前案例的构建或编辑命令。按契约替换示例文件名，按要求设定 `--dpi`。

本地编辑示例的 [SVG 夹具](examples/external_route_svg.txt) 以文本保存，自测时复制为临时 `.svg` 文件。

## 复核运行结果

```bash
python /skills/weekly-skill/scripts/route_audit.py --input-dir /input --svg /app/output/apparatus_route.svg --result /app/output/result.json --report /app/output/audit.json
```

编辑任务向审计同时传入 `--source-svg` 原件。审计比对清单与 SVG、端口和终止、原文顺序、证据及嵌套契约，并重渲染验证 PNG、PDF 与当前 SVG。打开实际产物检查文字、箭头、管路可读性和颜色。复杂排版、扫描件和跨文件顺序需补充人工核对。将可以确认的结果、来源定位、变更与导出检查保留在 `/app/output`。无法完整交付时保留可用产物，在 `run_status` 和 `uncertainties` 记录具体边界。
