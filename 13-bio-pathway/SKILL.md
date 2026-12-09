---
name: sci-bio-pathway
description: >-
  依据给定科研文献或实验记录生成或局部编辑生物机制图与信号通路图，核对实体、区室、调控方向与定量编码，
  交付可编辑分层 SVG、PNG/PDF 预览及可复核的实体、边和来源记录。
---

# 生物机制图与通路图

## 读取输入与工具清单

在 `/app/work` 读取 `/input/case.json`、`/input/task.md` 及实际材料。按案例要求读取原始 PDF、表格、文字或可编辑 SVG，保留原始 `case_id` 与 `output_contract`。先保存结果检查点与运行环境探针。

```bash
python /skills/weekly-skill/scripts/pathway_builder.py probe --input-dir /input --output /app/output/result.json --probe-out probe.json
```

探针查找 `environment/resources.yaml`，也接受 `--resources`。实际命令和模块探测决定可用能力。PDF 查引文时默认尝试 pypdf，再尝试 pdftotext。扫描页或抽取失败时记录页码、失败原因与待复核内容。

## 按证据绘制或编辑

- 给实体填写 `id`、`label`、`kind`、`compartment`、相对输入目录的 `source_file`、原文 `quote` 及可用的 PDF 页码 `page`。仅在来源支持时声明实体类型和区室。缺失或无法辨别时使用 `unspecified`，保留待确认项。
- 给边填写有向 `source`、`target`、`relation` 和能支持该方向的原文锚点。证据有明确疑问时用 `unknown` 和图面问号。引文应包含双方实体和关系动词，定量引文应包含实体及对应的原始数值。
- 将案例专属字段写入 `contract_fields`，自行核对完整交付件及字段。定量标签可以使用 `fold_change` 或与引文字面一致的 `quantitative_label`。使用 [README.md](README.md) 中的命令和样例字段。

```bash
python /skills/weekly-skill/scripts/pathway_builder.py build --input-dir /input --spec pathway_spec.json --svg /app/output/pathway.svg --render --out-dir /app/output --result /app/output/result.json
```

现有 SVG 用 `edit --source-svg … --edits …`。基于原 SVG 的已有 ID 识别要改的图元。使用示例 `examples/external_pathway_svg.txt` 时，先将其复制为临时 `.svg`。遇到外部 SVG 时，按图面和来源为相关组补充 README 描述的语义属性，再执行局部改动。保存变更前后版本与受影响的 ID，离开输出目录的临时副本存于 `/app/work`。

## 审计并保存运行状态

```bash
python /skills/weekly-skill/scripts/pathway_audit.py --input-dir /input --svg /app/output/pathway.svg --result /app/output/result.json --report /app/output/audit.json --update-result
```

核对每个实体与边的来源文件、页码、定位引文、方向、可编辑图元、区室几何与图例。审计会重新读取 SVG 并独立比对清单、原材料以及预览。核对 PNG/PDF 实际显示、字体与标签阅读顺序，记录原文中无法定位或需要人工判断的语义。缺附件、渲染失败、未验证预览或未解决审计项时保留已完成的交付件，将运行状态记为 `partial` 或 `indeterminate` 并注明原因。
