---
name: sci-data-figure
description: >-
  从科研 CSV、TSV 或 JSON 数据生成柱状图、折线图、散点图与热图，或保留原 SVG 注释并调整样式、重新绑定数据。
  交付可编辑 SVG、可用时的 PNG/PDF、逐图元来源与导出审计。用于源数据关联、图表返修与投稿格式检查。
---

# 科研数据图表生成与编辑

先读 /input/case.json、实际提供的 task.md 和附件。根据实际表头、单位与任务选择图型。保留原 case_id 和 output_contract。检查输入的误差线含义与样本量，缺失时在结果中明确记录。全部最终文件放在 /app/output。探测 Harbor 提供的 environment/resources.yaml 和当前进程可用的库、字体及渲染器。

```bash
python /skills/weekly-skill/scripts/chart_builder.py inspect --input-dir /input --output /app/output/result.json --profile-out /app/work/data_profile.json
```

从实际数据填写 chart_spec.json。参考 [调用示例](README.md) 声明表路径、列映射、坐标标签与单位、误差字段和口径。根据 case.json 把额外契约字段及其内容放进 contract_fields。导出和来源字段在脚本运行后按实际交付内容填写。

```bash
python /skills/weekly-skill/scripts/chart_builder.py build --input-dir /input --spec /app/work/chart_spec.json --out-dir /app/output
```

折线支持真实数值横轴和明确的分类横轴。散点缺失横轴时写入排除记录，热图缺失值保留为遮罩格，误差值缺失时保留数据点。数据和图元按源文件、行、列、图元 ID 对应。

已有可编辑 SVG 时使用 restyle。对工具生成的 SVG 可直接更新颜色、字体、标签及物理尺寸。对外部 SVG 用 restyle_spec.json 中的 svg_edits 按现有 ID 修改样式或文字，人工核验原图的数据对应关系。旧表更新时使用 rebind 和 --data-file。可用同一文件名重新读取更新后的表。保留自定义 SVG 节点，核查重绑后独立标注的位置及对应对象。

```bash
python /skills/weekly-skill/scripts/chart_builder.py restyle --input-dir /input --spec /app/work/chart_spec.json --restyle /app/work/restyle_spec.json --source-svg /input/figure.svg --out-dir /app/output
python /skills/weekly-skill/scripts/chart_builder.py rebind --input-dir /input --spec /app/work/chart_spec.json --source-svg /app/output/figure.svg --data-file updated.csv --out-dir /app/output
```

```bash
python /skills/weekly-skill/scripts/chart_audit.py --input-dir /input --result /app/output/result.json --report /app/output/audit.json
```

核验 result.json 中的契约、来源与不确定项。审计读取实际文件比对源值、SVG 编辑性和图例，并检查 PNG/PDF 页尺寸、DPI、内容差异和文件哈希。查看预览并复核字体字形、图面遮挡、科学标注以及期刊专属要求。导出或检查受限时保留已完成的 SVG 和溯源，记录缺失项和运行状态。
